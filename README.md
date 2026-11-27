# hermes-langfuse-toolkit

Самостоятельный Python-пакет для синхронизации инструкций **Hermes ↔ Langfuse Skills API**. Публикует версионированные пакеты, обнаруживает конфликты и применяет проверенные версии к native-файлам Hermes с резервными копиями и восстановлением после прерывания.

Не требует соседнего репозитория, Docker Compose или отдельного сервера toolkit. Runtime-зависимостей Python нет: используется стандартная библиотека, Python **3.11+**, Linux/POSIX (`fcntl`, Unix file permissions). Для активации нужен отдельно установленный Hermes; для удалённого хранилища — Langfuse с доступным **Skills API**. Это не Prompt Management, telemetry-плагин и не LLM-редактор: toolkit сам не вызывает модели, не собирает трейсы и не запускает расписание.

## Быстрый старт

### 1. Соберите и установите пакет

Из корня этого репозитория, с установленным `uv`:

```bash
uv build
uv pip install --python /path/to/hermes/environment/bin/python \
  dist/hermes_langfuse_toolkit-0.1.0-py3-none-any.whl
/path/to/hermes/environment/bin/hermes-langfuse --help
```

Для runtime-операций используйте **интерпретатор установки Hermes**, который может импортировать `gateway.status`; `hermes_cli` должен указывать на executable той же установки. Установка пакета сама по себе не устанавливает Hermes или Langfuse и не меняет homes. Не подключайте исходники через `PYTHONPATH`.

### 2. Создайте явную конфигурацию

Скопируйте [`examples/policy.json`](examples/policy.json) в свой приватный каталог и замените пути/URL. Минимальный пример для отдельного Hermes home:

```json
{
  "role": "researcher",
  "profile": "default",
  "home": "/srv/research/home",
  "package": "research-policy",
  "langfuse_base_url": "https://langfuse.example",
  "status_home": "/srv/research/home",
  "hermes_cli": "/path/to/hermes/environment/bin/hermes"
}
```

`home` — существующий home целевого агента; `status_home` — home gateway, чей `gateway_state.json` действительно отражает его занятость. У общего gateway для нескольких профилей это может быть корневой home, а не home конкретного профиля. При неизвестном/занятом статусе применение откладывается: отсутствие файла **не означает idle**. Не создавайте фиктивный idle-файл для обхода защиты.

- Отдельный home: `profile="default"`, например `/srv/research/home`.
- Именованный профиль `analyst`: ровно `<root>/profiles/analyst`, `profile="analyst"`.
- Пара `/srv/research/home` + `profile="analyst"` отвергается: native resolver направил бы команду в другой home.
- Идентификаторы `role`, `profile`, `package`: до 48 символов, lowercase, цифры, дефис; суммарное `{package}-{role}` — до 64.
- Неизвестные ключи JSON запрещены. Секреты в policy не помещаются.

Удалённое имя пакета получается как **`{package}-{role}`**, здесь `research-policy-researcher`. Его primary `SKILL.md` обязан содержать именно это имя. На диске он расположен в `skills/{package}/SKILL.md`.

### 3. Передайте credentials и сначала проверьте состояние

Задайте `LANGFUSE_PUBLIC_KEY` и `LANGFUSE_SECRET_KEY` через ваш secret manager либо скрытый ввод в Bash:

```bash
read -r -s -p 'Langfuse public key: ' LANGFUSE_PUBLIC_KEY; printf '\n'
read -r -s -p 'Langfuse secret key: ' LANGFUSE_SECRET_KEY; printf '\n'
export LANGFUSE_PUBLIC_KEY LANGFUSE_SECRET_KEY

/path/to/hermes/environment/bin/hermes-langfuse check --config /private/policy.json
```

Toolkit получает ключи только из окружения процесса, сам не открывает `.env`, `auth.json` или другие credential stores. URL берётся из policy. Вне разрешённых локальных хостов требуется HTTPS; redirects не выполняются.

### 4. Явно выберите источник первого состояния

```bash
# Уже есть проверенный пакет с меткой production в Langfuse:
hermes-langfuse pull --config /private/policy.json

# ИЛИ: локальный полный пакет проверен, его нужно опубликовать и активировать:
hermes-langfuse push --config /private/policy.json
```

Выберите **один** вариант, не выполняйте оба подряд вслепую. Пустое удалённое хранилище не заполняется выдуманными инструкциями: для `push` заранее подготовьте полный локальный пакет. Явные `push`/`pull` разрешают выбор стороны и сохраняют заменяемые managed-байты в backup; конфликтующий обычный `sync` не перезаписывает операторские правки. Для нового draft вне рабочего home используйте review workflow ниже.

## Команды

| Команда | Действие |
|---|---|
| `check` | Сравнение без создания lock/cache и без восстановления/записи |
| `candidate --bundle draft.json --output review.json` | Приватный review manifest, без загрузки и активации |
| `push --candidate review.json --approve-sha256 HASH` | Публикация и активация точно согласованного draft |
| `push` | Явный выбор локальной стороны: публикация, promotion и активация |
| `pull` | Явный выбор удалённой `production`, с backup заменяемых файлов |
| `auto` | Разрешение однозначного drift; **может публиковать и менять production** |
| `sync` | Только download/poll; никогда не публикует |
| `apply --version 12` | Однократное применение immutable-версии, без изменения production |

Каждой команде передавайте `--config /private/policy.json`. Результат — один JSON-объект; успех — exit 0, conflict/busy/deferred/error — ненулевой код. Исключение: pre-gateway bootstrap при недоступном API может завершиться успешно только с полностью проверенным last-good состоянием. HTTP bodies и значения credentials в ошибки не выводятся.

`apply` — **не постоянный pin**: следующий `sync` обычно вернёт текущую `production`. Для долгосрочного отката сначала отдельно согласуйте promotion нужной версии через официальный CLI/MCP или UI Langfuse, проверьте immutable-версию и метку, затем выполните `pull`.

## Draft и approval

Draft — полный JSON-объект `native/path → точная UTF-8 строка` **вне live home**. Обязательны:

- `SOUL.md`;
- `memories/USER.md`;
- `memories/MEMORY.md`;
- `skills/{package}/SKILL.md`.

На удалённой стороне USER/MEMORY/primary SKILL отображаются в `USER.md`, `MEMORY.md`, `SKILL.md`; primary references — в `references/...`. Дополнительные Markdown skills сохраняют native-пути. Передавайте неизменённые managed-файлы тоже: bundle не является patch; отсутствие необязательного managed-файла означает намеренное удаление при активации, с backup. Неподконтрольные файлы не включаются в транзакцию.

```bash
hermes-langfuse candidate --bundle /private/draft.json \
  --output /private/review.json --config /private/policy.json
# Просмотрите review.json локально и подставьте напечатанный SHA256:
hermes-langfuse push --candidate /private/review.json \
  --approve-sha256 REVIEWED_SHA256 --config /private/policy.json
```

Manifest создаётся с mode `0600`, содержит exact bytes, diff, identity и отдельные preconditions для live snapshot, baseline и удалённого пакета. Существующий output-файл не заменяется. Перед публикацией исходные условия проверяются повторно; прерывание возобновляется через durable receipt, без принятия новых операторских правок за baseline. Schema 1 поддерживается для старого local-drift workflow, schema 2 — для внешних draft. Без `--bundle` рассматриваются текущие локальные изменения.

Это **trusted-operator workflow, а не независимая граница доступа**: обычные `push`/`auto` остаются write-capable. Обязательное внешнее approval требует разделения прав/credentials. Подробности: [редактор, promotion и активация](docs/editor-workflow.md).

## Безопасность и ограничения

- До 24 файлов, 32 KiB на файл, 128 KiB суммарного текста; HTTP request/response до 256 KiB, timeout 10 секунд; journal/draft JSON до 2 MiB.
- Path traversal, symlinks/hardlinks, чужой владелец, исполняемые scripts/assets и неподдерживаемые metadata отклоняются. Extra skills допускают только `name`/`description`; каталог pristine bundled skills задаётся явно через `bundled_skills`.
- Exact UTF-8/CRLF сохраняются; нормализация frontmatter используется только для валидации.
- Неизвестный/занятый native status блокирует активацию и recovery, кроме явно разрешённого pre-gateway bootstrap (`bootstrap=true`). Это не флаг обхода idle для работающего gateway.
- Lost POST response не повторяется вслепую. Immutable content и production проверяются readback; неожиданные пользовательские labels, например `staging`, не затираются автоматически.
- Нужен один publisher на удалённый пакет: локальный `flock` и read-before-promote **не являются distributed CAS**. Idle sample также не является глобальной блокировкой приёма задач.
- Refresh применяется к следующим turns. История, прошлые prompt snapshots и авторизации не переписываются.

Формат состояния сохраняет историческое имя **`.media-sync/`**: `active.json`, `candidate.json`, `journal.json`, `publication.json`, `lock`, `backups/`. Это локальный совместимый формат, не зависимость от внешнего проекта. **Не переименовывайте и не удаляйте существующее состояние.** Старый opt-in API/переменные окружения сохранены только в [legacy adapter](docs/legacy-compatibility.md); generic CLI использует явный `Config`.

## Python API и дополнительные параметры

```python
from hermes_langfuse_toolkit import Config, using, sync, reconcile

config = Config(role="researcher", profile="default", home="/srv/research/home",
                package="research-policy", langfuse_base_url="https://langfuse.example",
                status_home="/srv/research/home", hermes_cli="/path/to/hermes/bin/hermes")
with using(config):
    report = reconcile.reconcile(config.home, config.role, mode="check")
```

`sync` и `reconcile` — модули; `using` изолирует policy через `ContextVar`. Low-level activation/recovery не заменяют высокоуровневые операции с lock/idle gate. Не вызывайте их из agent tool для обхода согласования.

Дополнительные поля `Config`: `bundled_skills` — абсолютный путь к реальному pristine-каталогу; `hermes_cli` — executable (default `hermes`); `bootstrap` — false; `allow_http_hosts` — localhost/127.0.0.1 по умолчанию. Все home/catalog paths абсолютные.

В wheel включён официальный Langfuse Agent Skill с LICENSE и references, pin указан в `data/langfuse/VENDORED.json`. Он не устанавливается в home автоматически. Официальный Langfuse CLI/Node/MCP поставляются отдельно; telemetry-плагин Hermes тоже настраивается отдельно.

## Проверки и локальная сборка

```bash
python -B -m unittest discover -s tests -v
python -B scripts/build_release.py
# В отдельном venv после установки wheel, из каталога вне checkout:
/path/to/isolated/python /path/to/toolkit/scripts/smoke_installed.py
# Необязательный native smoke: нужен закэшированный pinned Hermes image и Docker
python -B scripts/prove_native_profiles.py
```

`build_release.py` фиксирует build dependencies и `SOURCE_DATE_EPOCH`, создаёт wheel/sdist и manifest хешей исходников/артефактов. Он ничего не публикует и не выполняет Git-операций. Wheel воспроизводим; byte-for-byte воспроизводимость sdist не гарантируется из-за timestamp metadata.

`smoke_installed.py` проверяет реально установленный пакет, ресурсы и CLI через HTTP/subprocess fixtures: pull, no-op, candidate/approval/push, rollback, unknown-status refusal и offline last-good. Native status/CLI в нём — **явные fixtures, не работающая установка Hermes**. `prove_native_profiles.py` отдельно проверяет реальный resolver и CLI refresh в изолированном pinned image без сети и рабочих mounts. Эти проверки не заменяют live Skills API acceptance или новые model turns на вашем deployment.
