# employee-retention-system

People Analytics & Risk Prediction System: локальна інформаційно-аналітична система прогнозування відтоку персоналу та емоційного вигорання на основі методів машинного навчання. Розробляється в межах магістерської роботи.

> Статус: у розробці. Поточний стан і наступні кроки описані в [HANDOFF.md](HANDOFF.md), план — у [docs/PLAN.md](docs/PLAN.md).

## Запуск середовища розробки

Потрібен [uv](https://docs.astral.sh/uv/).

```powershell
uv python install 3.12
uv sync
copy .env.example .env    # і змініть секрети
uv run pytest
uv run ruff check .
```

## Запуск застосунку

```powershell
uv run python -m people_analytics.db.seed          # один раз: база й демо-користувачі (збережіть паролі)
uv run python -m people_analytics.demo.synthetic   # один раз: DEMO-файл у data/imports/
uv run python app.py                               # http://127.0.0.1:7860
```

Увійдіть як `hr_demo`, відкрийте «Імпорт даних» і завантажте DEMO-файл. Застосунок доступний лише з цього комп'ютера.

На вкладці «Рекомендації» показано поради для організації чи команди, а HR може створити з поради HR-ініціативу й порівняти показники до і після неї. Відкриті відповіді аналізуються за словником на цьому ж комп'ютері, без мовних моделей і зовнішніх сервісів.

PDF-звіти (командний, організаційний, індивідуальний) формуються на вкладці «Формування звітів». Система їх не зберігає, тому завантажуйте файл одразу.

## DEMO-дані

```powershell
uv run python -m people_analytics.demo.synthetic          # шаблон + DEMO-файл у data/imports/
uv run python -m people_analytics.demo.synthetic --template-only
```

DEMO-файл містить **синтетичні** дані (позначка DEMO в імені файлу, на аркуші «Інфо» і у властивостях книги). Це не реальні працівники.

DEMO-тексти побудовано за тими самими темами, що й словник. Тому збіги на них **не є** оцінкою якості аналізу текстів: для неї потрібні реальні відповіді, розмічені вручну.

Активна методика — `v2` (у ній додано відкрите питання про поточний стан). Файли, створені за `v1`, імпортуються й далі.

## База даних і демо-користувачі

```powershell
uv run python -m people_analytics.db.seed                  # створити БД + hr_demo / manager_demo / admin_demo
uv run python -m people_analytics.db.seed --reset-passwords
uv run alembic upgrade head                                # міграції вручну (застосунок робить це сам)
```

Аналітична БД — `data/database/people_analytics.db` (лише псевдонімізовані дані), таблиця відповідності ID ↔ особа — окремий файл `data/database/identity.db`. Паролі демо-користувачів задаються в `.env` (`PA_DEMO_*_PASSWORD`) або генеруються й показуються один раз.
