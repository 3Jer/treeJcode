# Headless 压缩事件计量

## 范围

通过 CompactionResult、压缩完成或失败事件、Headless JSONL 传递已提交的摘要调用用量。保留取消语义、普通工具字段和原有会话累计方式。无跨仓导入，不修改模型协议。

## 契约

compact_event.usage 与 llm_response.usage 同构，含 input_tokens、output_tokens、cache_read_tokens、cache_write_tokens，表示本次压缩内各次摘要调用之和。final.usage 已包含该值。PrismEval 透传到 ATIF extra.events，按字段补齐历史轨迹中未归因的差额。未携带用量的旧事件继续兼容。

## 验收

运行 `make check`。离线 FakeLLMClient 触发紧急压缩，断言摘要 300 输入与 10 输出，累计 550 输入与 30 输出。
