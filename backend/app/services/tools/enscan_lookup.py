"""ENScan_GO 工商信息聚合查询 — 通过本地 ENScan_GO API service 调用.

R3++ (2026-04-28): ENScan_GO 已部署到 prod /opt/enscan, pm2 进程 enscan-api,
监听 http://127.0.0.1:31000. 本工具是它的 backend 包装.

R5.1 (2026-04-28): plugin 状态重新托底 (现场调试后的真实情况):
  - **tyc plugin**: 可用但不稳定. 有 cookies (tycid + auth_token) 后:
      · 某些公司名 (如 '腾讯') 能完美运行, 拿 App / ICP / 微信公众号 / 小程序等完整数据
      · 某些公司名 (如 '阿里巴巴(中国)有限公司') 会触发 Go panic (index out of range
        in tianyancha.go:124 searchBaseInfo) — 犹为严重: panic 会杀死整个
        enscan-api 进程, 后续请求全部 ConnectError
  - **miit plugin**: 需要外部 ICP_Query 服务 (config app.miit_api).
      R5.2 (2026-04-28): 已部署 HG-ha/ICP_Query 到 在 127.0.0.1:16181, 配置生效.
      未配置时会进入无限重试循环, 阻塞 worker pool
  - **aqc/kc/rb plugin**: config.yaml 里 cookie 为空, 调用必返 empty
  - **qimai/kuan/aladdin plugin**: 状态未详细验证, 但不依赖付费数据源, 默认可试

  默认策略 (R5.2): plugins='' 时默认 'miit,qimai,kuan,aladdin' (miit 已配置可用, 加回默认)
  指定 tyc 可用 (给 panic warning).
  工商基础字段 (统一社会信用代码/法人/注册资本) 优先用 aiqicha_lookup (R5, 更稳).

依赖外部:
  - ENScan_GO API service 必须运行于 127.0.0.1:31000 (pm2 进程 enscan-api)
  - cookie 配置在 tools/enscan/config.yaml (prod: /root/.enscan/config.yaml)
  - app.miit_api: 需部署外部 HG-ha/ICP_Query 服务 (仓库: github.com/HG-ha/ICP_Query)

环境变量:
  ENSCAN_API_BASE: 默认 http://127.0.0.1:31000, 可在 .env 覆盖
"""
import os
import httpx

ENSCAN_API_BASE = os.environ.get('ENSCAN_API_BASE', 'http://127.0.0.1:31000')
_TIMEOUT = 90  # R5.1: TYC 调天眼查 capi 需 30-60s, 给 90s 余量 (原 30s 会超时)

# R5.1: 默认 plugin 白名单 — 跳过高风险的 tyc (panic隔项) + miit (需外部服务)
# + 无 cookie 的 aqc/kc/rb. 调用方要可靠拿到 app/小程序数据请显式传 plugins='tyc'.
# R5.2 (2026-04-28): miit 已部署 HG-ha/ICP_Query 服务 (127.0.0.1:16181) 并配置生效, 加回默认.
_DEFAULT_SAFE_PLUGINS = 'miit,qimai,kuan,aladdin'

# R5.2: 各 plugin 的状态描述与警告文案. miit 已配置不再警告.
_PLUGIN_WARNINGS = {
    'tyc': 'tyc plugin 不稳定: 某些公司名会触发上游 Go panic (杀死整个 enscan 进程). 调用前建议先用 aiqicha_lookup 拿到规范公司名',
    'aqc': 'aqc plugin 需 config.yaml.cookies.aiqicha cookie, 未配置时返 empty',
    'kc': 'kc plugin 需 快查 cookie, 未配置时返 empty',
    'rb': 'rb plugin 需 风鸟 cookie, 未配置时返 empty',
}
# miit 已从 risky 移出 (R5.2 ICP_Query 部署后). tyc 仍有 panic 风险, 保留.
_RISKY_PLUGINS = set(_PLUGIN_WARNINGS.keys())

SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'enscan_lookup',
        'description': (
            '【企业 App/小程序/ICP/微信公众号查询】通过 ENScan_GO 查询中国企业的'
            '**非工商基础**信息 — 其下属 App / 微信小程序 / 微信公众号 / ICP 备案 / 微博 / '
            '七麦 App / 酷安 / 阿拉丁小程序等. '
            '⚠️ 不要用本工具查统一社会信用代码/法人/注册资本 — 请用 `aiqicha_lookup` (更准更稳). '
            '【Plugin 状态 (R5.1 现场验证)】: '
            'tyc 可用但不稳定 (部分公司会触发上游 panic 杀死进程); '
            'qimai/kuan/aladdin 默认可试; '
            'miit 需先部署 ICP_Query 服务; '
            'aqc/kc/rb 未配置 cookie. '
            '推荐用法: 先 aiqicha_lookup 拿到规范公司名, 再 enscan_lookup({name:"规范名", plugins:"tyc"}) 拿 App/小程序.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'name': {
                    'type': 'string',
                    'description': '企业全称(完整名称效果最好,如"腾讯控股有限公司"). 推荐先用 aiqicha_lookup 拿到规范名再传过来',
                },
                'plugins': {
                    'type': 'string',
                    'description': (
                        '逗号分隔的 plugin 名. 不传默认 "miit,qimai,kuan,aladdin" (R5.2: miit 已配置加回). '
                        '可选值及当前状态:'
                        ' tyc(天眼查聚合 - 可用但某些公司名会 panic);'
                        ' miit(工信部 ICP - R5.2 本地 ICP_Query 服务已配置);'
                        ' qimai(七麦 App - 默认可试);'
                        ' kuan(酷安 - 默认可试);'
                        ' aladdin(阿拉丁小程序 - 默认可试);'
                        ' aqc/kc/rb (缺 cookie, 不推荐).'
                    ),
                },
                'invest': {
                    'type': 'integer',
                    'description': '可选,股权穿透层级 (默认 100=不限). 仅 tyc/aqc plugin 用得上',
                },
            },
            'required': ['name'],
        },
    },
}


async def execute(name: str = '', plugins: str = '', invest: int = 100, **_kwargs) -> dict:
    """主入口 — 给 LLM 调用. 实际打到本地 ENScan_GO API service.

    R5 (2026-04-28): plugins 默认 _DEFAULT_SAFE_PLUGINS, 跳过崩溃的 tyc + 无 cookie 的 aqc/kc/rb.
    """
    name = (name or '').strip()
    if not name:
        return {'ok': False, 'error': '参数 name 不能为空'}
    if len(name) < 2 or len(name) > 80:
        return {'ok': False, 'error': f'name 长度异常 ({len(name)})'}

    # R5: plugins 归一化 — 空 / 'all' / 'default' 都映射到安全白名单
    plugins_norm = (plugins or '').strip().lower()
    if plugins_norm in ('', 'all', 'default'):
        plugins_norm = _DEFAULT_SAFE_PLUGINS

    # R5.1: 检查是否含有已知 risky plugin, 给精确的 warning
    requested_plugins = {p.strip() for p in plugins_norm.split(',') if p.strip()}
    risky_used = requested_plugins & _RISKY_PLUGINS
    warnings = [_PLUGIN_WARNINGS[p] for p in sorted(risky_used) if p in _PLUGIN_WARNINGS]

    params = {'name': name, 'invest': str(int(invest or 100)), 'type': plugins_norm}

    url = f'{ENSCAN_API_BASE}/api/info'
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            r = await client.get(url, params=params)
    except httpx.ConnectError as e:
        # R5.1: ConnectError 重点法: 如果刚刚传了 tyc, 很可能是 panic 杀死了 enscan-api 进程
        crashed_hint = ''
        if 'tyc' in requested_plugins:
            crashed_hint = (
                ' 【重要提示】本次传了 tyc plugin, 并且出现 ConnectError — '
                'enscan-api 进程可能已被上游 Go panic 杀死. '
                '建议运维重启服务, 下一次调用请不要用 tyc 查这个公司.'
            )
        return {
            'ok': False,
            'error': (
                f'无法连接 ENScan_GO 服务 ({ENSCAN_API_BASE}).{crashed_hint} '
                f'检查 pm2 进程 enscan-api 是否运行: pm2 list | grep enscan'
            ),
        }
    except (httpx.RequestError, httpx.TimeoutException) as e:
        return {
            'ok': False,
            'error': f'ENScan 请求失败: {type(e).__name__}: {str(e)[:200]}',
        }

    if r.status_code != 200:
        return {
            'ok': False,
            'error': f'ENScan API HTTP {r.status_code}: {r.text[:200]}',
        }

    try:
        body = r.json()
    except Exception:
        return {'ok': False, 'error': f'ENScan 返回非 JSON: {r.text[:200]}'}

    # ENScan_GO 标准响应:{"code": 200, "data": {...}, "message": "..."}
    if body.get('code') != 200:
        return {
            'ok': False,
            'error': f"ENScan 错误 code={body.get('code')}: {body.get('message', '未知')}",
        }

    data = body.get('data') or {}
    if not data or (isinstance(data, dict) and not any(data.values())):
        # 空 data 通常意味着:1) 公司不存在 2) 无 cookie 调付费源
        return {
            'ok': True,
            'result': {
                'searchedName': name,
                'pluginsUsed': plugins_norm,
                'empty': True,
                'warnings': warnings,
                'message': (
                    f'ENScan 未返回数据。可能原因: (a) 公司名不精确 — 试用完整名称; '
                    f'(b) 该数据源需要 cookie — 当前只有免费 plugin 可用 (miit/qimai/kuan/aladdin); '
                    f'(c) 公司确实不在数据源中。建议改用 aiqicha_lookup 拿工商基础, web_search 拿动态信息。'
                ),
            },
        }

    return {
        'ok': True,
        'result': {
            'searchedName': name,
            'pluginsUsed': plugins_norm,
            'warnings': warnings,
            'data': data,
        },
    }
