# Langfuse verification (local, synthetic data)

Taken 2026-11-24 against Langfuse v4.83.0 OSS from `deploy/langfuse/docker-compose.yml`, after
`npm run telemetry:demo-langfuse` (a scripted and a live-mode conversation, mocked model transport).
`verify-output.txt` is the output of `npm run telemetry:verify-langfuse` on that data.

1. `langfuse-1-tracing-list.png`: the Tracing table, Input column empty on every row.
2. `langfuse-2-trace-coach-turn-empty-input-output.png`: one trace, latency (0.16s) and 140 tokens; Input and Output empty.
3. `langfuse-3-coach-turn-metadata-outcome-prompt-version.png`: `coach.turn` metadata: outcome (`app.reply_kind`, `app.step`) and `app.prompt_version`.
4. `langfuse-4-gen-ai-chat-model-tokens-latency.png`: `gen_ai.chat`: model, input/output tokens, latency.

`verify-negative-output.txt`: the verifier on the same data plus one deliberately bad trace (steps in `backend/README.md`); it exits 1 and names the trace and the observations.
