# Запуск

## Требования

- Python 3.12+
- [uv](https://github.com/astral-sh/uv)
- Nix (для оценки `config/*.nix`)
- Docker (опционально, для мониторинга)

## Установка

```bash
uv sync
export PYTHONPATH="generated:$PYTHONPATH"
```

При необходимости сгенерировать gRPC-стабы для Yandex STT:

```bash
./scripts/generate_yandex_stt.sh
```

## Конфиг

По умолчанию используется `config/config.nix`. Переопределение:

```bash
export TWITCHER_MAIN_CONFIG_PATH=config/config.nix
```

Секреты — в `config/secrets.nix` (не коммитьте реальные ключи).

Подписки и провайдеры настраиваются в `config/__global__/` и `config/subscriptions/`.

## Запуск бота

```bash
uv run main
```

Или через task в Zed: **Run App**.

Логи пишутся в stderr и в `logs/app.log`.

## Мониторинг

```bash
docker compose up -d
```

| Сервис     | URL                      |
|------------|--------------------------|
| Prometheus | http://localhost:10000   |
| Grafana    | http://localhost:3000    |

Пароль Grafana — из `GRAFANA_PASSWORD` в окружении / `.env`.

## Devcontainer

Откройте репозиторий в Dev Container (`.devcontainer/`). После создания контейнера выполнится `uv sync` и генерация STT-стабов.
