# Bug D 探针结果（2026-04-29）

## 测试方法

最小化探针 `_test_tool_call.py`（带 tools+tool_choice='required'）+ `_test_no_tools.py`（基础连通），覆盖 .env 当前所有 source 的关键 model。

## 结果矩阵

| src | model | 基础连通 | tool_calls 支持 | 备注 |
|----|----|----|----|----|
| 1 | grok-4.20-fast | ✅ 200 | ❌ 出 content 不出 tool_calls | 假装支持 |
| 1 | deepseek-v4-flash | ⚠️ Timeout | ⚠️ Timeout | BlazeAI 路由副本不稳 |
| 1 | deepseek-v4-pro | ✅ 200 | ❌ 出 content 不出 tool_calls | 假装支持 |
| 1 | qwen3.6-plus | ✅ 200 | ❌ 出 content 不出 tool_calls | 假装支持 |
| 1 | **moonshotai/kimi-k2.5** | ✅ 200 | ✅ **finish=tool_calls, args 完整** | 唯一可用！ |
| 2 | claude-sonnet-4-6 | ❌ 400 ExceededBudget | — | **预算耗尽** |
| 2 | claude-opus-4-7 | ❌ 400 ExceededBudget | — | **预算耗尽** |
| 2 | gpt-5.1 | ❌ 400 ExceededBudget | — | **预算耗尽** |
| 2 | gemini-2.5-pro | ❌ 400 ExceededBudget | — | **预算耗尽** |
| 2 | gemini-3-flash-preview | ❌ 400 ExceededBudget | — | **预算耗尽** |
| 0 | DeepSeek-V4-Pro | ❌ 402 余额不足 | — | **AIPing 充值过期** |
| 0 | Qwen3.6-Plus | ❌ 402 余额不足 | — | **AIPing 充值过期** |
| 0 | Kimi-K2.6 | ❌ 402 余额不足 | — | **AIPing 充值过期** |
| 0 | GLM-5 | ❌ 402 余额不足 | — | **AIPing 充值过期** |

## 关键发现

### Source 2 (Zeabur) 错误原始内容

```
ExceededBudget: User=b3bc3c0d-af05-44a1-8c51-f6c95d63d9ac
over budget. Spend=20.67835568, ...
```

被 `_safe_error_for_client` 翻译成"服务调试中,暂时不可用,请稍后再试"，前端用户看不出实际原因是预算超支。

### Source 0 (AIPing) 错误原始内容

```json
{"code": 402, "msg": "您的余额不足，请前往充值中心进行充值", "data": null}
```

也被翻译成"服务额度调整中,请稍后再试"。

### Source 1 (BlazeAI) tool_calls 探测

仅 `moonshotai/kimi-k2.5` 真正发出 OpenAI 标准协议的 `delta.tool_calls[]`：

```json
finish_reason="tool_calls"
tool_calls=[{
  "id": "...",
  "function": {
    "name": "get_current_time",
    "arguments": "{\"tz\": \"Asia/Shanghai\"}"
  }
}]
```

其他 BlazeAI 模型即使设置 `tool_choice='required'` 也无视，直接生成 content 字符串伪装成回答。

## 影响 / 修复路径

### 当前唯一可用方案（短期）

**所有需要工具调用的 job（企业调查 / enterprise 模板）必须强制使用 `kimi-k2.5`**。BlazeAI 上的其它模型在 enable_tools 启用时会全部生成幻觉报告。

### 待充值后的真正修复（中期）

1. 让运维充值 Source 2 (Zeabur) → claude-sonnet-4-6 + gpt-5.1 + gemini-2.5-pro 都是原生支持 fc 的优秀候选
2. 让运维充值 Source 0 (AIPing) → DeepSeek-V4-Pro / Qwen3.6-Plus / Kimi-K2.6 是国产 fc 完整实现
3. 充值后跑同一探针验证

### 必做：增加监控（长期）

`.env` 的 API key 余额耗尽是悄无声息的。运维感知不到 → 用户开始抱怨"服务调试中" → 才查日志 → 发现是预算问题。建议加 cron 或 health check：每天清晨 ping 一次每个 source 的 `/v1/models` 或最便宜模型，发现 402/budget 错误时通知。

## 立即应做的修复（不依赖充值）

### A. .env 收敛 BlazeAI 模型清单

把 `API_SOURCE_1_MODELS` 改为：
```
moonshotai/kimi-k2.5,grok-4.20-fast,deepseek-v4-pro,qwen3.6-plus,...
```
让 kimi-k2.5 成为列表第 1 个（前端默认选第 1 个）。

或者引入"工具支持"标签机制，前端在 enable_tools=true 时只展示支持工具的 model。

### B. backend fail-fast 兜底

job_runner 第 1 轮 tool loop 后检查 evidence 表，如果 enable_tools=1 但 0 行：
- status='failed'
- error_msg='当前选定模型不支持工具调用，请改用 moonshotai/kimi-k2.5'

防止用户被假报告骗。

### C. 让上游错误不被翻译吞掉（可选）

在 admin 路径加个 `?raw_error=1` 选项绕过 `_safe_error_for_client`，让管理员调试时能看到 ExceededBudget / 402 之类的具体原因。
