# People Analytics & Risk Prediction System — архітектура, стек, план реалізації

## Context

Репозиторій `employee-retention-system` порожній: є лише README, LICENSE і `.idea`. Python у PATH не знайдено. Потрібно з нуля побудувати локальну систему на Gradio для магістерської роботи, за ТЗ v1.0. Вона імпортує Excel-опитування, рахує індекси, ризик вигорання й індикатор наміру звільнитися, показує динаміку з кольоровою індикацією, NLP-фактори, рекомендації, PDF-звіти та розмежовує доступ для HR, Manager і Admin. ML-моделі запускаються лише тоді, коли даних достатньо.

Рішення, погоджені з користувачем:
- **Дані:** реальних поки немає. Робимо шаблон Excel за опитником із ТЗ і генератор синтетичних даних з позначкою **DEMO**. Реальний файл пізніше підключимо через конфіг мапінгу колонок.
- **Доступ:** справжній логін. Паролі зберігаються як bcrypt, вхід через Gradio, права перевіряються в сервісному шарі.
- **Рівні ризику:** 3 рівні (низький, середній, високий). «Критичний» є в конфігу, але вимкнений.
- **Оточення:** uv + Python 3.12.

---

## 1. Стек технологій

| Шар | Технологія | Чому саме вона |
|---|---|---|
| Мова / оточення | **Python 3.12**, **uv** (`pyproject.toml` + `uv.lock`) | Відтворюване оточення, одна команда для запуску |
| UI | **Gradio 5.x** (`gr.Blocks`, `gr.Tabs`) | Вимога ТЗ. Має вбудований `auth=` з callable, а в обробниках доступне `gr.Request.username` |
| Графіки в UI | **Plotly** (`gr.Plot`) | Інтерактивні лінійні графіки, гістограми ризиків, heatmap команд |
| Графіки в PDF | **matplotlib** (PNG у пам'яті) | Не тягне Chromium/kaleido, стабільно працює офлайн |
| БД | **SQLite** + **SQLAlchemy 2.0** (ORM, типізовані моделі) + **Alembic** (міграції) | Локальна БД з обмеженнями цілісності, транзакціями і можливістю розширювати схему |
| Дані | **pandas**, **NumPy** | Оброблення та агрегації |
| Читання Excel | **openpyxl** (.xlsx, лише читання, без макросів), **xlrd** (.xls), стандартний `csv` | Перевірка формату за magic bytes (`PK` / OLE), ліміт розміру |
| Конфігурація | **pydantic v2** + **pydantic-settings** (`.env`), **PyYAML** для методики | Формули, ваги, пороги, `direction`, кодування шкал зберігаються в YAML з версією, а не в коді |
| ML | **scikit-learn** (LogisticRegression, DecisionTree, RandomForest, HistGradientBoosting, DummyClassifier, `GroupKFold`, `CalibratedClassifierCV`, `permutation_importance`), **joblib** | Інтерпретована базова модель, коректна валідація, калібрування |
| Пояснення | коефіцієнти LogReg × значення ознак; **SHAP** як опційна залежність `[explain]` для дерев | Пояснення без важких залежностей у MVP |
| NLP | правила зі словником ключових фраз, **pymorphy3** + `pymorphy3-dicts-uk` (лематизація української), лексиконна тональність; пізніше TF-IDF + LogReg | Локально, прозоро, з оцінкою впевненості та статусом «Потребує перевірки» |
| PDF | **ReportLab** (platypus) + шрифт **DejaVu Sans** у `assets/fonts` | Коректна кирилиця, таблиці, нумерація сторінок |
| Безпека | **bcrypt** (паролі), **HMAC-SHA256** із секретом з `.env` (псевдонімізація ID), **cryptography/Fernet** (шифрування бекапів) | ТЗ 16.2: не використовувати простий хеш ПІБ |
| Тести / якість | **pytest**, **pytest-cov**, **ruff**, **pypdf** (перевірка тексту PDF у тестах) | Автотести за переліком ТЗ §20 |

---

## 2. Архітектура (шари)

```
UI (Gradio)  →  Services (бізнес-логіка + access control)  →  Repositories  →  SQLAlchemy / SQLite
                        ↑
            Methodology config (YAML, версіонований)   ML (train/evaluate/predict/explain)
```

Принципи:
- **Контроль доступу в сервісах, а не в UI.** Кожна публічна функція сервісу приймає `Principal` (user_id, role, team_ids, permissions). Функції з індивідуальними даними починаються з `require(principal, Permission.VIEW_INDIVIDUAL)`. Командні агрегати проходять через `anonymity_guard`: n < порогу (5) → `SuppressedResult`. Це стосується також фільтрів і перехресних зрізів: guard перевіряє розмір після фільтрації. Менеджерські сервіси повертають лише агрегатні DTO, у яких полів з ID немає взагалі.
- **Таблиця відповідності ID ↔ особа** живе в окремому файлі БД (`identity.db`). Доступ до неї має лише право `VIEW_IDENTITY`. Адмін не отримує його автоматично.
- **Чотири незалежні рівні оцінки:** індекси (формули), rule-based ризики, статистика, ML. Система повноцінно працює без ML.
- **Версіонування:** кожен `EmployeeMetric` і `Prediction` зберігає `methodology_version` / `model_version`. Стара версія ніколи не перераховується непомітно.

### Структура проєкту

```
employee-retention-system/
├── pyproject.toml, uv.lock, .env.example, README.md
├── app.py                         # точка входу: init БД, auth, збирання UI
├── config/methodology/v1.yaml     # питання, шкали, домени, ваги, пороги, direction
├── config/column_mapping.yaml     # мапінг колонок Excel → question_id
├── assets/fonts/DejaVuSans*.ttf
├── data/{database,imports,exports,backups,models}/   (у .gitignore)
├── src/people_analytics/
│   ├── settings.py                # pydantic-settings
│   ├── methodology.py             # завантаження/валідація YAML → dataclasses
│   ├── db/{base.py, models.py, session.py, repositories.py}
│   ├── db/migrations/             # alembic
│   ├── security/{auth.py, access_control.py, pseudonymization.py, audit.py}
│   ├── services/
│   │   ├── import_service.py      # parse → validate → preview → commit (транзакція)
│   │   ├── validation_service.py  # критичні/некритичні помилки, логічні суперечності
│   │   ├── metrics_service.py     # нормалізація, індекси, engagement, burnout, intent
│   │   ├── risk_service.py        # рівні ризику, фактори
│   │   ├── dynamics_service.py    # дельти, колір за direction, перевірка порівнюваності
│   │   ├── analytics_service.py   # індивідуальна/командна/організаційна аналітика
│   │   ├── nlp_service.py
│   │   ├── recommendation_service.py
│   │   ├── initiative_service.py
│   │   └── reporting_service.py   # PDF
│   ├── ml/{dataset.py, readiness.py, train.py, evaluate.py, predict.py, explain.py}
│   ├── demo/synthetic.py          # генератор DEMO-даних і шаблону Excel
│   └── ui/{layout.py, dashboard.py, import_tab.py, company_tab.py, team_tab.py,
│           employee_tab.py, risks_tab.py, factors_tab.py, dynamics_tab.py,
│           recommendations_tab.py, initiatives_tab.py, ml_tab.py, reports_tab.py,
│           settings_tab.py, components.py}
├── tests/  (test_import, test_metrics, test_dynamics, test_permissions, test_ml, test_nlp, test_reports)
└── docs/{data_dictionary.md, methodology.md, ml.md, user_manual.md, limitations.md, test_report.md}
```

---

## 3. Модель даних (SQLite)

Сутності ТЗ §15.2 з такими уточненнями:
- `Employee`, `Team`, `User` (role, password_hash, M2M `user_teams`), `Survey` (methodology_version), `MethodologyVersion` (version, yaml_snapshot, item_set_hash).
- `Question` (question_id, block, text, scale_type, reverse, domain, methodology_version).
- **`Submission`** (employee_id, survey_id, **team_id_snapshot**, submitted_at, import_id), UNIQUE(employee_id, survey_id). Команда фіксується на момент опитування, щоб переходи між командами не спотворювали динаміку. Це доповнення до ТЗ.
- `SurveyResponse` у довгому форматі: submission_id, question_id, numeric_value, text_value, answer_category.
- `AttritionEvent` (event_date + event_date_precision {exact, month, quarter, approx}, source_type {retrospective, survey, hris}, outcome, actual_termination_date). Дата події, дата відповіді та дата звільнення зберігаються окремо.
- `EmployeeMetric` (metric_name, value | NULL, status {ok, insufficient, unreliable}, n_valid/n_total, calculation_version).
- `Prediction`, `ModelVersion` (status {draft, demo, active, rejected}, metrics JSON, dataset_hash).
- `TextClassification` (response_id, factor, confidence, algorithm_version, needs_review).
- `ConsistencyFlag`, `HRInitiative`, `Recommendation`, `ImportLog`, `AuditLog` (без паролів і текстів відповідей).
- `IdentityMap` в окремому `identity.db`.

---

## 4. Алгоритми розрахунку (усі параметри в `v1.yaml`)

- **Нормалізація** шкали 1–5: `(X−1)/4×100`; зворотне кодування `6−X` для пунктів з `reverse: true`. Частотна шкала: ніколи…майже завжди → 0/25/50/75/100.
- **Доменний індекс** = середнє валідних нормалізованих відповідей, якщо заповнено щонайменше `min_valid_ratio` пунктів (припущення: ≥ 2/3). Інакше статус «Недостатньо даних», значення NULL. Домени: Task, Workload, Recovery (пункти 5–6 блоку 3), Manager, Team, Compensation, Development.
- **Engagement Index** = Σ(domain × weight), сума ваг = 1. У v1 ваги рівні й мають позначку *«попередні, не валідовані»*. Якщо бракує доменів: ваги перенормуються, коли є ≥ 4 із 6 доменів, а результат отримує статус `unreliable` (припущення).
- **Burnout Risk Index** = середнє нормалізованих частот блоку 6 (вище означає гірше).
- **Attrition Intent Indicator** (а не прогноз!) = зважене середнє трьох складових: думки про звільнення (0..100), обернена готовність залишитися (5→0), активність пошуку роботи (0..100). Ваги в конфігу (припущення: 0.4/0.3/0.3).
- **Рівні:** 0–33 / 34–66 / 67–100. Межі мають позначку «технічні, не наукові нормативи».
- **Фактори ризику:** домени нижче порогу + вибрані у блоці 7 (Q4/Q5) + NLP-категорії. Усе мапиться на довідник із 15 факторів ТЗ §9.1.
- **Динаміка:** `Δ = current − previous`. Корисна зміна: `Δ` для `higher_is_better` і `−Δ` для `lower_is_better`. Якщо корисна зміна > 5 → зелений, < −5 → червоний, інакше (включно з ±5) жовтий. Немає попереднього значення → «Немає попередніх даних». Порівняння блокується з попередженням, якщо різні `item_set_hash` / методики, n < порогу або склад респондентів змінився > X% (припущення: 50%). Для команд завжди показуються n та охоплення.
- **Логічні суперечності** (ТЗ §6.2) пишуться у `ConsistencyFlag` і ніколи не змінюють відповіді.

---

## 5. ML-модуль

- **readiness.py** перевіряє пороги з конфігу (припущення: ≥ 100 мічених спостережень, ≥ 30 подій звільнення, ≥ 2 хвилі, ≥ 50 унікальних працівників). Якщо умови не виконані, навчання не запускається, а система показує причину і перелік даних, які потрібно зібрати.
- **dataset.py** будує знімки на дату опитування t: ознаки беруться лише з відповідей ≤ t, мітка = звільнення в (t, t+H] з H = 6 міс. (налаштовується). Знімки, де t+H > дати останнього спостереження, цензуруються. Дата звільнення ніколи не стає ознакою.
- **train/evaluate.py**: `Pipeline` (імпутація + масштабування всередині CV), `GroupKFold` за employee_id і часовий holdout на останній хвилі. Моделі: Dummy → LogisticRegression (базова) → RandomForest / HistGradientBoosting. Метрики: Accuracy, Precision, Recall, F1, ROC-AUC, PR-AUC, Confusion Matrix, Brier score і крива калібрування.
- **Активація:** модель стає `active`, лише якщо PR-AUC помітно кращий за Dummy і калібрування прийнятне. На синтетичних даних модель отримує статус `demo` і всюди показується з банером «Демонстраційна модель на синтетичних даних».
- **Burnout-модель** — така сама інфраструктура з регресією або класифікацією зміни індексу на наступну хвилю. У UI вона ніколи не називається «клінічним» прогнозом.

---

## 6. NLP і рекомендації

- **NLP v1:** очищення тексту → визначення мови (евристика за символами і/ї/є/ґ) → лематизація через pymorphy3 → збіг зі словником `config/nlp_factors_uk.yaml` → кілька факторів на текст, confidence = покриття збігами. Якщо confidence < порогу, ставиться позначка «Потребує перевірки». Тональність визначається за лексиконом. Зовнішні API не використовуються.
- **Рекомендації:** бібліотека `config/recommendations.yaml`. Кожен фактор мапиться на шаблони з усіма полями ТЗ §11.4: проблема, дані, дія, очікуваний результат, роль, термін, перевірка. Пріоритет = серйозність × частота × впевненість, показуємо топ-N. AI-генерація відкладена до появи безпечної локальної моделі.

### 6.1. LLM: локальна open-source через Ollama, опційна і вимкнена за замовчуванням

- **Ядро системи не залежить від LLM.** Індекси, ризики, NLP v1 і рекомендації рівнів 1–2 детерміновані. LLM — це лише рівень 3 (ТЗ §11.2) і порівняльний експеримент для NLP (ТЗ §9.2).
- **Провайдер:** **Ollama** (`http://localhost:11434`), модель класу 7–14B з нормальною українською, наприклад сімейства Qwen або Gemma. Конкретну модель обираємо після міні-оцінювання на 30–50 розмічених вручну DEMO-текстах: збіг категорій з еталоном, частка «вигаданих» факторів.
- **Абстракція `LLMProvider`** (`src/people_analytics/llm/`): `NullProvider` (за замовчуванням), `OllamaProvider`. Вмикається через `LLM_PROVIDER=ollama` у `.env`.
- **Запобіжники:**
  - для рекомендацій у модель передаються лише агреговані знеособлені дані (індекси команди, частоти факторів, n ≥ поріг);
  - для класифікації тексту — тільки текст відповіді без ID, команди й дат;
  - вихід береться у форматі JSON-схеми і перевіряється: фактор має бути з довідника, цитата-обґрунтування має реально бути в тексті, інакше ставиться `needs_review`;
  - у UI вихід позначається «Згенеровано AI, потребує перевірки»; модель і версія промпту зберігаються.
- **Frontier-модель (хмарна)** не використовується з реальними анкетами, бо ТЗ §16.5 вимагає окремого аналізу ризиків і явного дозволу. Інтерфейс провайдера дозволяє додати її пізніше, але в MVP її немає.

---

## 7. Етапи реалізації (кожен закінчується тестами й показом результату)

0. **Оточення:** користувач встановлює uv (`winget install astral-sh.uv`), далі `uv python install 3.12`, `uv init`, додаємо залежності, ruff, pytest, `.gitignore` для `data/` і `.env`.
1. **Методика й дані:** `v1.yaml` (усі питання ТЗ §5), `methodology.py`, шаблон Excel, генератор DEMO-даних (3 хвилі, ~150 працівників, 6 команд, одна з них < 5 осіб для перевірки анонімності, ретроспективні події, звільнення). Тести конфігу.
2. **БД і безпека:** моделі SQLAlchemy, Alembic, псевдонімізація, bcrypt-логін, `Principal`, `access_control`, аудит, сід демо-користувачів. Тести `test_permissions`.
3. **Імпорт:** parse → validate (критичні/некритичні помилки з рядком, колонкою, значенням, описом і порадою) → preview → дублікати (cancel/skip/replace + журнал) → транзакційний commit, експорт звіту помилок. Тести за ТЗ §20.1.
4. **Аналітичне ядро:** метрики, ризики, фактори, динаміка, суперечності. Тести ТЗ §20.2–20.3, включно з 84→63, 35→85, 70→73, 70→66, 80→40, 40→80 і межами ±5.
5. **UI Gradio:** логін, вкладки за ролями, дашборд, компанія, команди, профіль працівника (HR), ризики, динаміка, фільтри через guard. Ручна перевірка в браузері під HR і Manager.
6. **PDF-звіти:** індивідуальний, командний (знеособлений для менеджера), організаційний. Тести через pypdf: кирилиця, відсутність ID і імен у менеджерському звіті, придушення малих команд.
7. **NLP + рекомендації + HR-ініціативи** (порівняння до/після з застереженням про причинність). Опційно `OllamaProvider` + оцінювання LLM-класифікації проти словникової на DEMO-розмітці. Тести використовують фейковий провайдер, тож Ollama для них не потрібна.
8. **ML:** readiness, dataset, train/evaluate/explain, вкладка моделей, статуси demo/active. Тести на відсутність витоку даних (групи не перетинаються, часовий порядок).
9. **Документація і фінал:** README, словник даних, methodology.md, ml.md, інструкція користувача, обмеження, звіт про тестування, бекап/відновлення.

MVP (ТЗ §24) охоплює етапи 0–6, далі йдуть 7–9. Після кожного етапу зупиняюся для огляду.

---

## 8. Перевірка

- `uv run pytest --cov` після кожного етапу; `uv run ruff check`.
- `uv run python -m people_analytics.demo.synthetic` генерує `data/imports/demo_*.xlsx` з позначкою DEMO.
- `uv run python app.py` → вхід під `hr_demo`: імпорт DEMO-файлу, перегляд аналітики, динаміки, PDF. Вхід під `manager_demo`: видно лише свою команду, немає вкладки «Профіль працівника», мала команда придушена, у PDF немає ID.
- Негативні тести доступу: виклик сервісів напряму з `Principal(role=manager)` має кидати `PermissionDenied`.

## Позначені припущення (потрібне підтвердження перед відповідними етапами)

- min_valid_ratio = 2/3; рівні ваги engagement; ваги intent 0.4/0.3/0.3; поріг зміни складу 50%.
- Пороги ML readiness (100 / 30 / 2 хвилі / 50); горизонт H = 6 міс.
- Блок вигорання в v1 авторський (ТЗ §5.7). Перехід на CBI потребує нової версії методики, а не правки v1.
