"""2026-05-08 Phase E3: OpenTelemetry minimal integration.

为什么需要:
  Chat 一次请求链路是:
    前端 fetch → middleware/auth → routers/chat.send → query_advisor →
    chat_planner (tool calling 循环) → tools/web_search (并发多 tool) →
    services/ai_proxy.proxy_stream → 上游 LLM (SSE) → SSE generator →
    前端 reader
  任何一环慢/失败现在只能靠 stderr `[ai_proxy]` print 找. 没有 trace ID
  串联整个链路, debug 是噩梦.

  OpenTelemetry 给:
    - 自动 instrumentation: FastAPI 路由 + httpx 出站 + SQLAlchemy SQL
    - 手动 instrumentation: chat_planner / tools 关键 step 用 tracer.start_as_current_span
    - 默认 exporter: ConsoleSpanExporter (stderr 看, dev 友好)
    - 生产 exporter: 设 OTEL_EXPORTER_OTLP_ENDPOINT (Jaeger/Tempo/Grafana)
      自动切 OTLPSpanExporter (HTTP protobuf), 不需要改代码.

启用方式:
  KM_OTEL_ENABLED=1                       开启 (默认 0 = 关, 不影响老部署)
  OTEL_EXPORTER_OTLP_ENDPOINT=http://...  生产 OTLP collector 端点
  OTEL_SERVICE_NAME=km-chat-backend       默认值, 一般不用改
  OTEL_RESOURCE_ATTRIBUTES=env=prod,...   附加 resource attrs

DOC:
  - OpenTelemetry Python: https://opentelemetry.io/docs/languages/python/
  - FastAPI auto-instrument: https://opentelemetry-python-contrib.readthedocs.io/
"""
from __future__ import annotations

import os
import sys


_INITIALIZED = False


def init_otel(app=None) -> bool:
    """Init OTel SDK + instrumentation. 调用时机: main.py lifespan 启动期.

    Args:
        app: FastAPI 实例, 用于 FastAPIInstrumentor.instrument_app(app).
            None 时只 init SDK 不做 FastAPI auto-instrument.

    Returns:
        True if OTel was initialized; False if disabled or failed.

    幂等: 重复调用 no-op (避免 reload 期间重复 instrument).
    """
    global _INITIALIZED
    if _INITIALIZED:
        return True

    # 默认关 — 老部署升级到含 OTel 包的版本不会自动开启, 减少风险.
    if os.getenv('KM_OTEL_ENABLED', '0').strip() not in ('1', 'true', 'yes', 'on'):
        return False

    try:
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource, SERVICE_NAME
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import (
            BatchSpanProcessor,
            ConsoleSpanExporter,
        )

        # Resource: service identity + 任意附加 attrs (env, version, host).
        # OTEL_RESOURCE_ATTRIBUTES env var 自动被 SDK pick up.
        resource = Resource.create({
            SERVICE_NAME: os.getenv('OTEL_SERVICE_NAME', 'km-chat-backend'),
        })

        provider = TracerProvider(resource=resource)

        # Exporter 选择:
        #   - 设了 OTEL_EXPORTER_OTLP_ENDPOINT → OTLP HTTP (生产)
        #   - 没设 → Console (dev/CTF lab, span 直接打 stderr)
        otlp_endpoint = os.getenv('OTEL_EXPORTER_OTLP_ENDPOINT', '').strip()
        if otlp_endpoint:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
            print(f'[otel] OTLP exporter -> {otlp_endpoint}', file=sys.stderr)
        else:
            provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
            print('[otel] ConsoleSpanExporter (dev mode, set OTEL_EXPORTER_OTLP_ENDPOINT for prod)',
                  file=sys.stderr)

        trace.set_tracer_provider(provider)

        # === Auto-instrumentation ===
        if app is not None:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
            FastAPIInstrumentor.instrument_app(app)

        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        HTTPXClientInstrumentor().instrument()

        # SQLAlchemy: 用 sync engine instrument 不可行 (项目用 async).
        # 用 enable_commenter=True 让 SQL 注释包含 trace_id, db slow log 能定位 trace.
        try:
            from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
            from ..database import engine
            SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine, enable_commenter=True)
        except Exception as e:
            print(f'[otel] SQLAlchemy instrument failed (non-fatal): {type(e).__name__}: {e}',
                  file=sys.stderr)

        _INITIALIZED = True
        print(f'[otel] initialized. service.name={resource.attributes[SERVICE_NAME]!r}',
              file=sys.stderr)
        return True

    except Exception as e:
        # OTel 初始化失败绝不能阻塞应用启动 — 打告警继续跑.
        print(f'[otel] init failed (non-fatal): {type(e).__name__}: {e}', file=sys.stderr)
        return False


def get_tracer(name: str = 'km'):
    """获取一个 tracer. 即便 OTel 未启用, 这里也返回 NoOp tracer (零开销).

    用法:
        tracer = get_tracer(__name__)
        with tracer.start_as_current_span('my_operation') as span:
            span.set_attribute('user.id', user_id)
            ...
    """
    try:
        from opentelemetry import trace
        return trace.get_tracer(name)
    except ImportError:
        # opentelemetry-api 未装 (可能性低, 但防御性 import)
        return _NoOpTracer()


class _NoOpTracer:
    """零开销 fallback when OTel 未装."""
    def start_as_current_span(self, name, **kwargs):
        return _NoOpSpan()


class _NoOpSpan:
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def set_attribute(self, *args, **kwargs): pass
    def record_exception(self, *args, **kwargs): pass


__all__ = ['init_otel', 'get_tracer']
