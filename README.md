# Twitcher

бот для твича. смотрит стрим, читает чат, иногда отвечает если к нему обратились

по сути это искра (@isskkra) — сидит в чате, шарит контекст стрима, помнит всякое. конфиг на nix, модель через openai agents

## что внутри

- твич чат (читает / пишет)
- кадры и аудио со стрима
- транскрипция
- память
- personality / промпты / compaction
- всё крутится через event bus и провайдеры

## стек

python 3.12+, uv, nix-конфиг, prometheus/grafana если надо

как поднять: [SETUP.md](SETUP.md)

## структура

```
app/
  core/       # bus, cache, filters, config
  feature/    # ai_bot, extract, transcribe, memory, ...
config/       # nix: providers, modules, tools, prompts
monitoring/   # prometheus + grafana
```

## Roadmap
- [x] Base architecture
- [x] Twitch chat integration
- [x] Memory
- [x] Transcription (mostly)
- [x] Frame extraction
- [x] Prompt guidance for model
- [x] Personality
- [x] Twitch account setup
- [x] 0.1 Release ?
- [ ] Discord server integration
- [ ] LoRA for model based on twitch chat

## TODO List
- [ ] Model makes up whole events right in responses. How to fix ???
- [ ] Model responds to multiple topics in the same message
- [ ] Add way to include some data right before sending (e.g. images) instead of providing them every 10 seconds
- [ ] Some way to persist event state across restarts
- [ ] Make sending and anything that bot interacts with as a action but not event. Needed to provide proper response to model if something goes wrong
- [ ] Migrate to other logging tool that supports tracing for entire runs (Tempo)
- [ ] Add OpenTelemetry, Loki & Tempo support (or Sentry?)
