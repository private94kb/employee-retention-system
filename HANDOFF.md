# HANDOFF — передача контексту між чатами

> Цей файл — єдине джерело актуального стану проєкту для нового чату.
> Його оновлюють **в кінці кожного етапу** і комітять разом з етапом.

**Останнє оновлення:** 2026-12-09 · **Поточний стан:** усі етапи (0–9) завершено, методика v3 · **Далі:** розділ 7

---

## 1. Що це за проєкт

Магістерська робота: локальна інформаційно-аналітична система «People Analytics & Risk Prediction System». Вона прогнозує відтік персоналу та емоційне вигорання на основі анкет з Excel. Інтерфейс на Gradio, українською мовою.

- **Повне ТЗ:** `docs/TZ.md`. Посилання на кшталт «ТЗ §7.5» ведуть туди.
- **Затверджений план** (архітектура, стек, модель даних, алгоритми, етапи): `docs/PLAN.md`. Перед будь-якою роботою прочитайте обидва файли.

## 2. Правила роботи (обов'язково)

1. **Один етап — один коміт.** Робимо лише поточний етап із розділу 4 і не забігаємо наперед.
2. Наприкінці етапу:
   - звіряємо, що було потрібно і що зроблено;
   - запускаємо тести й лінтер;
   - оновлюємо цей файл;
   - робимо коміт.
3. **Пушить користувач, а не асистент.** Лише після пушу переходимо до наступного етапу.
4. Для кожного етапу користувач відкриває **новий чат**. Тому все, що потрібно наступному етапу, має бути в цьому файлі, `docs/PLAN.md` або в коді.
5. Якщо рішення впливає на дані, формули, безпеку чи методологію, його не вигадуємо. Пропонуємо варіант, позначаємо як припущення і питаємо користувача (ТЗ §25.2).
6. Синтетичні дані завжди мають позначку **DEMO**. Фіктивних ML-результатів не створюємо.
7. Мова спілкування з користувачем — українська або російська, мова інтерфейсу й документації — українська. Коментарі в коді можна писати англійською.

## 3. Оточення

- Windows 11, PyCharm. Python 3.12.16 встановлено через **uv 0.13.13** (поставлений через winget). Оточення в `.venv/`, версії зафіксовані в `uv.lock`.
- Після зміни PATH (його змінив winget) треба перезапустити термінал або PyCharm. Якщо `uv` не знаходиться:
  - у PowerShell: `$env:Path = [Environment]::GetEnvironmentVariable('Path','User') + ';' + [Environment]::GetEnvironmentVariable('Path','Machine')`;
  - у Git Bash шлях до uv не потрапляє взагалі, тому там викликайте інструменти напряму: `.venv/Scripts/python`, `.venv/Scripts/ruff`.
- Команди:
  - `uv sync` — встановити залежності;
  - `uv add <pkg>` — додати залежність;
  - `uv run pytest` — тести (5–15 хв залежно від завантаження комп'ютера);
  - покриття: перед `uv run pytest --cov=people_analytics` задайте `COVERAGE_CORE=sysmon`, інакше прогін триває понад 10 хв;
  - `uv run ruff check .` — лінтер;
  - `uv run python app.py` — застосунок на http://127.0.0.1:7860 (`--port`, `--open`).
- **Повільний перший імпорт (з'ясовано на етапі 1):** найперший імпорт важких бібліотек триває ~110 с, майже весь час іде на `sklearn` (scipy; ймовірно, антивірус і кеш байткоду). Повторний імпорт — ~4 с. Нічого не зависає. Якщо після оновлення залежностей перший запуск знову довгий, просто дочекайтеся його (тайм-аут команди ≥ 3 хв).
- У Git Bash кирилиця у виводі консолі може відображатися «кракозябрами» — це кодування консолі, а не файлів. У PowerShell вивід коректний.

## 4. Статус етапів (деталі в `docs/PLAN.md` §7)

| # | Етап | Статус |
|---|---|---|
| 0 | Оточення: uv, Python 3.12, залежності, `.gitignore`, `.env.example` | ✅ готово |
| 1 | Методика й дані: `config/methodology/v1.yaml`, `methodology.py`, шаблон Excel, генератор DEMO-даних, тести | ✅ готово |
| 2 | БД (SQLAlchemy + Alembic) і безпека (bcrypt, HMAC, Principal, access_control, аудит) | ✅ готово |
| 3 | Імпорт: parse → validate → preview → дублікати → транзакційний commit | ✅ готово |
| 4 | Аналітичне ядро: метрики, ризики, фактори, динаміка, суперечності | ✅ готово |
| 5 | UI Gradio з логіном і вкладками за ролями | ✅ готово |
| 6 | PDF-звіти (ReportLab + DejaVu Sans) | ✅ готово |
| 7 | NLP + рекомендації + HR-ініціативи (Ollama відкладено) | ✅ готово |
| 8 | ML: readiness, dataset, train/evaluate/explain, вкладка «Моделі» | ✅ готово |
| 9 | Документація, вкладка «Налаштування», резервні копії, фінальне тестування | ✅ готово |

MVP — етапи 0–6.

## 5. Що є в репозиторії зараз

```
pyproject.toml, uv.lock, .gitignore, .env.example   # з етапу 0 (стек, ruff line 100, pytest)
app.py                            # точка входу, викликає ui/server.main
alembic.ini                       # CLI Alembic (URL береться з settings, не з ini)
assets/fonts/                     # DejaVu Sans (звичайний і жирний) та ліцензія, для PDF
config/methodology/v1.yaml        # методика v1: шкали, метадані блоку 1, 43 питання, індекси,
                                  # рівні ризику, problem_threshold, динаміка, 15 факторів,
                                  # index_factor_map, список припущень A1–A12
config/methodology/v2.yaml        # v1 + відкрите питання OPEN_8; хеші індексів ті самі
config/methodology/v3.yaml        # активна: v2 + синонім «з керівником» і варіант all у stay_factors
config/nlp_factors_uk.yaml        # словник факторів і тональності (dict-uk-1)
config/recommendations.yaml       # бібліотека порад, межі часток, пріоритет (rec-uk-1)
config/ml.yaml                    # горизонт, пороги готовності, алгоритми, критерії активації (ml-1)
src/people_analytics/
  settings.py                     # Settings (pydantic-settings, PA_*), get_settings();
                                  # шляхи data/{database,imports,exports,backups,models}, methodology_path,
                                  # database_path, identity_database_path, demo_*_password
  methodology.py                  # load_methodology / parse_methodology / get_methodology (кеш);
                                  # валідація (MethodologyError зі списком усіх помилок);
                                  # Methodology.encode / encode_choices / choice_factors /
                                  # risk_level / item_set_hash; EncodingError; is_blank, normalize_label
  presentation.py                 # спільні для UI і PDF тексти, формати чисел, кольори
  data_schema.py                  # аркуші книги, ColumnSpec/SheetSpec, response_columns (з методики),
                                  # retro_columns, termination_columns, reference_lists, enum-и
                                  # DATE_PRECISION, RETRO_OUTCOMES, TERMINATION_TYPES, ключі «Інфо»
  demo/synthetic.py               # DemoGenerator → DemoDataset; build_workbook (шаблон або DEMO);
                                  # write_template, write_demo; CLI main()
  db/base.py                      # Base / IdentityBase (окремі metadata), naming convention, utcnow,
                                  # str_enum (VARCHAR + CHECK), enum-и: Role, MetricStatus, DatePrecision,
                                  # EventSource, EventOutcome, TerminationType, ModelStatus, ImportStatus,
                                  # DatasetType, InitiativeStatus, Recommendation*, FlagSeverity
  db/models.py                    # 20 таблиць аналітичної БД + IdentityMap (identity.db)
  db/session.py                   # create_db_engine (PRAGMA foreign_keys=ON), init_database → Database
                                  # (обидві БД, alembic upgrade head), session_scope, upgrade_database
  db/repositories.py              # UserRepository, TeamRepository (list_visible), MethodologyRepository
                                  # (register, незмінність версії), IdentityRepository (VIEW_IDENTITY + аудит)
  db/seed.py                      # seed_demo / CLI: методика v1, 6 DEMO-команд, hr/manager/admin_demo
  db/migrations/                  # env.py, script.py.mako, versions/0001_initial_schema.py,
                                  # 0002_import_support.py, 0003_texts_initiatives.py, 0004_models.py
  security/pseudonymization.py    # Pseudonymizer (HMAC-SHA256 → "E-" + 20 hex), InsecureSecretError,
                                  # get_pseudonymizer(settings, demo=...)
  security/auth.py                # hash_password / verify_password (bcrypt, 8 символів…72 байти),
                                  # authenticate → Principal | None, load_principal, make_gradio_auth
  security/access_control.py      # Permission, ROLE_PERMISSIONS, Principal, require / requires /
                                  # require_team / visible_team_ids / restrict_team_filter,
                                  # anonymity_guard / is_suppressed / SuppressedResult / count_respondents
  security/audit.py               # AuditAction, record / record_for, sanitize_details
  services/file_reader.py         # безпечне читання .xlsx/.xls/.csv → RawWorkbook (розширення + magic,
                                  # ліміт розміру, макроси, DOCTYPE, zip-бомби); FileRejected
  services/validation_service.py  # WorkbookValidator → ValidationResult (ParsedSubmission, ParsedEvent,
                                  # ImportIssue з Effect/Severity, ParsedFlag); без БД
  services/import_service.py      # ImportService: preview / commit / export_issues / purge_expired_files;
                                  # DuplicatePolicy, ImportBlockedError, ImportFailedError
  services/metrics_service.py     # compute_indices (чиста функція), store_metrics (у транзакції
                                  # викликача), stored_methodology, MetricsService.calculate_missing
  services/risk_service.py        # is_high_risk, is_problem, submission_factors, FactorSource
  services/dynamics_service.py    # compare → Change (delta, trend, color, reasons), composition_change
  services/aggregation.py         # build_report → GroupReport (без БД і без ID), режим strict
  services/analytics_service.py   # AnalyticsService: звіти, історія, профіль, сегменти, прапорці,
                                  # survey_options (команди й варіанти фільтрів), employee_answers
  services/reporting_service.py   # ReportingService: team_report / organization_report /
                                  # employee_report → ReportFile(name, content); Audience
  services/nlp_service.py         # TextAnalyzer.analyze (чиста функція), store_text_analyses,
                                  # analyze_missing (під час запуску застосунку)
  services/conclusion_service.py  # стан працівника, зв'язок із вигоранням і наміром піти; без БД
  services/recommendation_config.py   # завантаження й перевірка recommendations.yaml
  services/recommendation_service.py  # group_advice, employee_advice, RecommendationService
  services/initiative_service.py  # InitiativeService: list_initiatives / get / create / update
  services/model_service.py       # ModelService: surveys / set_known_until / readiness / train /
                                  # list_models / activate / predict / employee_predictions
  services/admin_service.py       # AdminService: list_users / create_user / update_user / journal /
                                  # parameters / teams
  services/backup_service.py      # create_backup / read_backup / restore_backup / list_backups;
                                  # BackupService.state / create (права й аудит)
  app_lock.py                     # data_lock: один запущений застосунок на теку даних
  backup.py                       # CLI: new-key / create / list / verify / restore
  ml/config.py                    # MLConfig, ModelKind, get_ml_config
  ml/dataset.py, split.py         # ознаки, мітки, цензурування; перевірна хвиля і групи працівників
  ml/readiness.py                 # check_readiness → «є / потрібно», підказки, попередження
  ml/features.py, train.py, evaluate.py   # підготовка ознак, вибір алгоритму, метрики, критерії
  ml/predict.py, explain.py       # рівень, надійність, внески ознак
  reports/document.py             # Document: верстка A4 на ReportLab, екранування, колонтитули
  reports/charts.py               # графіки matplotlib → PNG
  reports/content.py              # зміст трьох звітів
  ui/server.py                    # запуск: БД, кеш, журнал, параметри launch, PageMiddleware
  ui/layout.py                    # AppLayout: вкладки, спільні фільтри, зв'язки подій
  ui/context.py                   # AppContext (сервіси, principal, handler), Query, TENURE_BANDS
  ui/base.py                      # Page / ScopePage — контракт вкладки
  ui/components.py, charts.py     # HTML-блоки з екрануванням, CSS; графіки Plotly
  ui/{dashboard,import_tab,company_tab,team_tab,employee_tab,risks_tab,factors_tab,dynamics_tab,
      recommendations_tab,initiatives_tab,models_tab,reports_tab,settings_tab}.py
tests/conftest.py                 # settings/db/session у tmp_path, fast_hash (bcrypt rounds=4)
tests/test_smoke.py, test_methodology.py, test_synthetic.py, test_db.py, test_permissions.py,
test_import.py, test_metrics.py, test_dynamics.py, test_analytics.py, test_ui.py,
test_reports.py, test_nlp.py, test_conclusion.py, test_recommendations.py,
test_initiatives.py, test_ml_dataset.py, test_ml_training.py,
test_model_service.py, test_admin.py, test_backup.py,
test_docs.py                      # разом 754 тестів, покриття 97 %
docs/TZ.md, docs/PLAN.md, HANDOFF.md
docs/{user_guide,methodology,ml,data_dictionary,testing,limitations}.md
docs/superpowers/{specs,plans}/   # погоджені дизайни і плани етапів 7 та 8
```

### Ключові рішення етапу 1, на які спиратимуться наступні етапи

- **Кодування відповідей.** `encode()` повертає `EncodedAnswer(score, value, code, choices, text)`. `score` — 0–100. Порожня відповідь дає `score=None`, а не 0. Значення поза шкалою кидає `EncodingError`. Варіант можна записати в Excel кодом, підписом (без урахування регістру, пробілів і типу апострофа) або порядковим числом `value`.
- **Два види зворотного кодування.** `Question.reverse` — для негативно сформульованих питань, застосовується вже в `encode()` (у v1 таких немає). `IndexItem.reverse` — лише всередині індексу (B7_Q2 в `attrition_intent`: `100 − score`), його застосовує розрахунок індексу на етапі 4.
- **Індекси** мають `kind`: `mean` (середнє, ТЗ §7.2), `weighted` (зважене, ваги перенормовуються на валідні пункти) і `composite` (engagement з доменів, `min_components: 4`, при неповних доменах — статус `unreliable`). Самі розрахунки — етап 4.
- **Рівні ризику** — інтервали `[min, max)`, останній закритий: low `[0, 34)`, medium `[34, 67)`, high `[67, 100]`. Для цілих значень це 0–33 / 34–66 / 67–100. «Критичний» вимкнений; щоб увімкнути, треба звузити `max` рівня high, інакше валідація повідомить про перетин.
- **`item_set_hash(index)`** — SHA-256 від пунктів індексу, їхніх формулювань, шкал і формули (для composite — рекурсивно від компонентів). Без аргументу — від усієї анкети. Однаковий хеш означає, що періоди можна порівнювати (ТЗ §8.5). Етап 2 зберігає його в `MethodologyVersion`, етап 4 перевіряє.
- **Книга Excel:** аркуші `Відповіді`, `Ретроспективні події`, `Звільнення`, `Довідник`, `Інфо`. Заголовки — коди (`employee_id`, `B2_Q1`…), описи — на «Довіднику» і в коментарях до заголовків. Множинний вибір (B7_Q4) — одна клітинка з варіантами через `; ` (приймається і `,`). На «Інфо» ключ `dataset_type` = `DEMO` / `TEMPLATE` / `REAL`.
- **DEMO-файл** (`uv run python -m people_analytics.demo.synthetic` → `data/imports/DEMO_survey_v1_seed42.xlsx` і `template_survey_v1.xlsx`): 3 хвилі (2026-03-16, 06-15, 09-14), ~133 респонденти на хвилю, 177 унікальних працівників, 6 команд («Юридичний відділ» = 4 особи), 39 звільнень, 27 нових, 6 переведень, 3.2 % пропусків, 52 ретроспективні події. Навмисно закладені аномалії для імпорту й перевірок (кількість — на аркуші «Інфо», ключі `anomaly_*`): 3× «не думав звільнятися» + активний пошук, 2× «прийняв рішення піти» + B7_Q2 = 5, 1× той самий працівник і опитування з іншою командою (дублікат), 1× дата звільнення раніше дати події.

### Ключові рішення етапу 2

- **Модель даних** (`db/models.py`): `users`, `teams`, `user_teams`, `employees`, `methodology_versions`, `questions`, `surveys`, `import_logs`, `submissions`, `survey_responses`, `attrition_events`, `consistency_flags`, `employee_metrics`, `model_versions`, `predictions`, `text_classifications`, `hr_initiatives`, `recommendations`, `audit_log`; в `identity.db` — `identity_map`.
  - Первинні ключі — цілі `id`; зовнішні коди окремо: `Employee.pseudonymous_id`, `Survey.code` (= `survey_id` з Excel), `Team.name`, `Question.code` (= `B2_Q1`, унікальний у межах версії методики).
  - `Submission`: UNIQUE(employee_id, survey_id), `team_id_snapshot` + `position/job_level/tenure_years_snapshot`, решта метаданих блоку 1 — JSON `context`.
  - `SurveyResponse`: `numeric_value` (сире 1–5), `score` (0–100, CHECK), `answer_category` (код single choice), `choices` (JSON кодів multi choice), `text_value`. **Пропущена відповідь — це відсутність рядка**, а не 0. UNIQUE(submission_id, question_id).
  - `AttritionEvent` зберігає і ретроспективні події (`source_type=retrospective`), і фактичні звільнення з аркуша «Звільнення» (`source_type=hris`, `outcome=left`, `actual_termination_date`, `termination_type`).
  - `EmployeeMetric`: CHECK «`value IS NULL` тоді й лише тоді, коли `status='insufficient'`», `0 ≤ value ≤ 100`, `n_total ≥ n_valid`; UNIQUE(submission_id, metric_name, calculation_version); є `item_set_hash`; `data_completeness` — властивість.
  - Enum-и зберігаються значеннями у VARCHAR з CHECK; невідоме значення відхиляється ще в SQLAlchemy.
- **Міграції:** `init_database()` сама робить `alembic upgrade head` для аналітичної БД і `create_all` для `identity.db`. Нову міграцію створюйте так: `uv run alembic revision --autogenerate -m "..."`. Тест `test_migration_matches_models` падає, якщо моделі змінили без міграції.
- **Методика в БД:** `MethodologyRepository.register()` ідемпотентний. Якщо під тим самим номером версії зберегти інший вміст (інший `item_set_hash`), буде помилка: змінена методика = нова версія. `index_hashes` зберігає хеш кожного індексу, `Question.domains` — індекси, до яких входить питання.
- **Права ролей** (`ROLE_PERMISSIONS`):
  - HR: усі аналітичні права (організація, команди, індивідуальні дані, тексти, прогнози, рекомендації, ініціативи), імпорт, звіти, `MANAGE_MODELS`;
  - Manager: лише `VIEW_TEAM_AGGREGATES`, `VIEW_RECOMMENDATIONS`, `VIEW_INITIATIVES`, `GENERATE_REPORTS` і лише для своїх команд (`user_teams`);
  - Admin: `MANAGE_USERS`, `MANAGE_SETTINGS`, `MANAGE_BACKUPS`, `MANAGE_MODELS`, `VIEW_AUDIT_LOG`. Доступу до відповідей і командної аналітики немає;
  - `VIEW_IDENTITY` не дає жодна роль, лише `User.extra_permissions`.
- **Анонімність:** `anonymity_guard(n, value | callable, min_size=None, total=None)`.
  - `n` — кількість **унікальних** респондентів **після** фільтрів (`count_respondents`).
  - Якщо задано `total`, придушується й підгрупа, у якої доповнення `0 < total − n < min_size`: інакше малу групу можна отримати відніманням.
  - `SuppressedResult` не містить точного n. Guard застосовується до всіх ролей однаково.
- **Псевдонімізація:** `Pseudonymizer.pseudonymize(id)` = `"E-" + HMAC-SHA256(secret, NFC(strip(id)))[:20 hex]`; `1042.0` і `"1042"` дають одне значення. Секрет `change-me`, порожній або коротший за 32 символи → `InsecureSecretError`, якщо не передано `demo=True` / `allow_insecure=True`.
- **Вхід:** `make_gradio_auth(session_factory)` → callable для `launch(auth=...)`. Кожна спроба записується в `AuditLog`. Для невідомого логіна введене ім'я **не** записується (туди часто випадково вводять пароль). Неактивний користувач не входить. У обробниках Gradio `load_principal(session, request.username)`.
- **Аудит:** `sanitize_details` прибирає ключі з `password/secret/token/key/hash/text/answer/comment/response/full_name/пароль` і обрізає рядки до 200 символів. Відкриті відповіді та ПІБ у журнал не потрапляють.
- **Демо-користувачі:** `uv run python -m people_analytics.db.seed`. `manager_demo` → «Маркетинг» і «Юридичний відділ» (4 особи — для перевірки придушення). Паролі беруться з `PA_DEMO_*_PASSWORD` або генеруються й друкуються один раз. Наявних користувачів сід не чіпає (`--reset-passwords` — щоб змінити).

### Ключові рішення етапу 3

- **Виклик:** `ImportService(session_factory, settings)`. `preview(principal, path, file_name=None, dataset_type=None)` даних у БД не пише; проблеми файлу повертає як `preview.issues`, а не винятком. `commit(principal, preview, policy="cancel", confirm_partial=False, confirm_replace=False, confirm_reimport=False)` → `ImportResult`.
- **Що робить помилка** (`Effect`):
  - `BLOCKS_FILE` — критична, імпорт неможливий;
  - `REJECTS_ROW` — критична, рядок виключено (немає або некоректні ID, `survey_id`, дата, команда);
  - `SKIPS_ROW` — повтор усередині файлу, береться перший рядок;
  - `DROPS_VALUE` — значення поза шкалою стає пропуском, анкета імпортується;
  - `CONFLICT` — запис уже є в БД; `NOTE` — лише повідомлення.
  - За наявності `REJECTS_ROW`, `SKIPS_ROW` або `DROPS_VALUE` потрібен `confirm_partial`, статус імпорту — `partial`. DEMO-файл теж вимагає `confirm_partial` через закладений дублікат.
- **Колонки:** без обов'язкових метаданих або питання зі score файл блокується. Відсутні відкриті питання й зайві колонки дають лише попередження, зайві не імпортуються.
- **`employee_id` (B1, варіант «б»)** завжди проходить через HMAC. Для REAL без надійного `PA_PSEUDONYM_SECRET` імпорт заблоковано. Секрет треба зберегти: після його зміни нові анкети не зв'яжуться зі старими.
- **Дублікати:** анкета — працівник + опитування (інша дата теж дублікат); ретроподія — працівник + дата відповіді + дата події + головна причина; звільнення — працівник + дата звільнення. `replace` охоплює лише конфлікти, показані в preview: якщо БД змінилася, потрібен новий перегляд. `ImportLog.details["replaced"]` містить коди змінених полів, але **не** старі значення. Заміна видаляє й пов'язані метрики анкети, тому після імпорту їх треба рахувати заново.
- **DEMO і REAL** не змішуються в одному опитуванні чи працівнику (`dataset_mix`).
- **Поточні команда, посада й `active` працівника** беруться з найновішої анкети та звільнень, а не з порядку імпорту.
- **Суперечності** (`ConsistencyFlag.rule_code`): `quit_no_but_job_search`, `decided_but_likely_stay`, `same_survey_different_team` (прив'язка до анкети), `termination_before_event` (прив'язка до події, `event_id`). У DEMO seed 42 перша трапляється 7 разів: 3 закладені + 4 випадкові.
- **Міграція 0002:** `AttritionEvent.final_decision_factor` і `situation_changed`; `ConsistencyFlag.event_id`, `submission_id` може бути NULL (CHECK: є анкета або подія).
- **Копії файлів:** `PA_IMPORT_RETENTION_DAYS=0` (типово) — копія взагалі не створюється. Інакше вона лежить у `imports_dir` як `import_<uuid>`, а `purge_expired_files()` видаляє прострочені (викликається після кожного commit).
- **Журнали** не містять відповідей. Рушій SQLAlchemy створюється з `hide_parameters=True`, щоб помилки SQL не показували дані.
- **CSV** містить лише аркуш відповідей (UTF-8 або Windows-1251); тип DEMO/REAL передається аргументом `dataset_type`.
- **Для етапу 5 (UI):** Gradio тримає власну тимчасову копію завантаженого файлу з вихідними ID — її треба видаляти після імпорту. `purge_expired_files()` варто викликати й під час запуску.
- **Не перевірено:** читання справжнього `.xls`. Бібліотеки для запису `.xls` немає, тому тест підміняє xlrd. Варто один раз імпортувати `.xls`, збережений з Excel.

### Ключові рішення етапу 4

- **Виклик:** `AnalyticsService(session_factory, settings)`; перший аргумент кожного методу — `Principal`.
  - Групи: `list_surveys`, `team_report`, `team_history`, `organization_report`, `organization_history`. Результат — `GroupReport` або `SuppressedResult` (він falsy, текст у `.message`).
  - Лише HR (`VIEW_INDIVIDUAL`): `list_employees`, `employee_profile`, `compare_employee`, `consistency_flags`, `factor_segments` (останній ще й `VIEW_ORG_AGGREGATES`).
  - Винятки: `PermissionDenied` (записується в `AuditLog`), `NotFoundError`, `ValueError` (неправильний період порівняння або фільтр).
- **Розрахунок** іде в транзакції імпорту: якщо він не вдався, імпорт скасовується. Для анкет, імпортованих до етапу 4, викличте `MetricsService(session_factory).calculate_missing(hr)`.
- **Методика береться зі знімка в БД** (`MethodologyVersion.yaml_snapshot`), а не з файлу. Тому зміна порогів у `v1.yaml` не діє на вже зареєстровану v1; потрібна нова версія.
- **Динаміка:** `Change.delta`, `trend` і `color` заповнені лише тоді, коли порівняння можливе; інакше причина в `reasons` / `messages`, а в `label` — текст для показу. Типово береться найближче раніше опитування, у якому група брала участь. DEMO і REAL не порівнюються.
- **Фактори:** для анкети — низькі домени, високе вигорання, B7_Q4 (`mention`), B7_Q5 (`main`). Частота рахується в унікальних респондентах. Ретроспективні події в ці частоти **не** входять, вони лише в `factor_segments`.
- **Режим `strict`** (немає `VIEW_INDIVIDUAL`, тобто менеджер):
  - розподіл ризиків видно, лише якщо непорожніх рівнів щонайменше два й у кожному ≥ 5 осіб (`distribution_hidden`);
  - фактори — лише від 5 осіб і без розбивки за джерелами;
  - якщо розподіл приховано, прибирається й фактор, похідний від цього індексу («Емоційне виснаження»), бо він розкривав би кількість людей з високим ризиком;
  - фільтри `GroupFilters` заборонені.
- **Сегменти факторів:** з сегмента «високе вигорання» виключено фактор, який сам визначається вигоранням (інакше збіг був би 100 % за побудовою). `notes` із застереженнями треба показувати в UI.
- **Відоме обмеження:** якщо після перегляду звіту дозавантажити одну анкету в те саме опитування, різниця двох середніх може розкрити її значення. Система цього не відстежує; імпортуйте хвилю цілком.

### Ключові рішення етапу 5

- **Як додати вкладку:** клас-нащадок `Page` (`build` створює компоненти, `render(principal, query, *inputs)` повертає значення `outputs`, `allowed` вирішує, чи показувати вкладку) і рядок у `AppLayout.pages`. Для вибору «організація або команда» є `ScopePage`.
- **Обробники** загортайте в `ctx.handler(fn)`: `fn` отримує `Principal`, щоразу завантажений з БД. Очікувані винятки (`PermissionDenied`, `NotFoundError`, `InvalidRequestError`) показуються користувачу, для решти — загальне повідомлення, а в `data/logs/app.log` ідуть лише тип винятку й місце в коді. Подіям задавайте `api_name=False`.
- **`InvalidRequestError(ValueError)`** — новий тип для неправильних параметрів у `AnalyticsService`; його текст безпечно показувати.
- **Період, порівняння й фільтри** (посада, рівень, стаж) спільні для всіх вкладок; фільтри бачить лише HR. Сегменти факторів рахуються без фільтрів, про це є повідомлення. Вкладка рахується, лише коли вона відкрита.
- **Відповіді працівника:** `employee_answers(principal, id, include_text=...)`. Відкриті тексти потребують ще й `VIEW_TEXT_RESPONSES`.
- **Завантажений файл** видаляється з кешу Gradio одразу після перегляду, а не після імпорту: для commit досить об'єкта `ImportPreview` у `gr.State` (живе годину). Кеш — `data/gradio_cache`, очищується під час кожного запуску. Другий екземпляр з тим самим `PA_DATA_DIR` не запуститься (етап 9).
- **Файли для завантаження** (звіт про помилки, PDF) віддавайте через `ui/base.publish(name, content)`: копія в кеші в теці з випадковим ім'ям. Самі теки `data/*` закриті через `blocked_paths`.
- **Нічого не виходить у мережу:** сервер слухає лише 127.0.0.1, телеметрію Gradio вимкнено, CSP блокує зовнішні адреси. У консолі браузера через це є повідомлення про заблокований `iframeResizer` — це очікувано.
- **`PageMiddleware`** вставляє в сторінку скрипт, що задає українську мову підписів Gradio і світлу тему незалежно від браузера. Темної теми немає.
- **Графіки:** лінія переривається між періодами, які не можна порівнювати. На одному графіку до 4 показників, колір закріплено за показником.
- **Правила показу (погоджено 2026-12-07, не впливають на розрахунки):** «команди з найбільш вираженими проблемами» впорядковано за кількістю проблемних сфер, далі за найнижчою залученістю, до 3 команд; межі стажу в фільтрі — 1, 3 і 5 років.
- **Чого немає:** окремого фільтра за відділом (в анкеті «Команда / відділ» — одна колонка); запису про вихід у журналі.
- **Gradio закріплено на 5.x.** Тести показують попередження про зміни в Gradio 6; оновлення потребуватиме правок у `layout.py`.

### Ключові рішення етапу 6

- **Дві версії командного звіту (погоджено 2026-12-07, варіант «А»).** HR обирає «для керівника» (знеособлена, типово) або «повна для HR» з позначкою «Не передавати керівнику» на кожній сторінці. Менеджер отримує лише першу.
- **Параметр `anonymous=True`** у `AnalyticsService.team_report` і `team_history` вмикає режим `strict` для HR; він може лише приховати більше. Результат збігається з тим, що бачить менеджер. З фільтрами респондентів така версія не формується.
- **Дані** беруться лише з `AnalyticsService`. Звіт не згадує опитувань, пізніших за вибраний період.
- **Індивідуальний звіт:** псевдонім, команда й посада на момент опитування, показники, фактори, динаміка, суперечності анкети. Без ПІБ, відповідей, відкритих текстів і минулих подій. Фільтри на нього не впливають.
- **Організаційний звіт** так само детальний, як сторінки HR, тому потребує `VIEW_INDIVIDUAL` і має позначку «Лише для HR».
- **Мала група:** `ReportUnavailableError`, файл не створюється.
- **Файл не зберігається** в `data/exports`: сервіс повертає байти, копія в кеші Gradio живе близько години.
- **Аудит:** `REPORT` (тип, ціль, опитування, версія, чи були фільтри) записується до видачі файлу. Відмови — `ACCESS_DENIED`.
- **Екранування:** абзаци ReportLab розуміють розмітку (навіть `<img>` зі шляхом до файлу), тому текст додавайте лише через методи `Document`. `check_anonymous` наостанок шукає псевдоніми у знеособленому звіті.
- **Спільні тексти й формати** змінюйте в `presentation.py`, щоб екран і PDF не розійшлися.

### Ключові рішення етапу 7

Повні правила й таблиці — `docs/superpowers/specs/2026-12-07-stage-7-nlp-recommendations-design.md` (погоджено 2026-12-07).

- **Методика v3** (2026-12-09) = v2 + у шкалі `stay_factors` синонім «Краща взаємодія з керівником» для `manager` (поле `aliases` варіанта) і варіант `all` «Усе перелічене» без фактора (A14, A15). Причина — формулювання в реальній анкеті. `aliases` входять у відбиток лише коли вони є, тож хеші v1/v2 у базі не змінилися. Динаміка факторів між v2 і v3 блокується (змінилася шкала B7_Q4/B7_Q5), динаміка індексів — ні.
- **Методика v2** = v1 + `OPEN_8`. Імпорт бере версію з аркуша «Інфо», тому файли v1 імпортуються далі; CSV без версії вважається файлом активної версії. Якщо в `.env` вказано `PA_METHODOLOGY_VERSION=v1`, діятиме v1.
- **Тексти аналізуються під час імпорту**, в тій самій транзакції. Тексти, імпортовані до етапу 7, аналізуються один раз під час запуску. Уже проаналізовані **не** перераховуються після оновлення словника. Періоди з різними версіями словника або різними відкритими питаннями порівнюються без текстів, з приміткою.
- **Фактори з текстів** (`FactorSource.TEXT`): лише `OPEN_8` і `B7_Q5_COMMENT`, лише впевнені. Індексів і рівнів ризику текст не змінює.
- **Керівник** не отримує факторів із текстів. Якщо в групі рівно мінімальна кількість респондентів, факторів немає (`factors_hidden`). Якщо фактор **не** стосується менше ніж 5 осіб, `FactorStat.count` і `share` дорівнюють `None` (`majority`) — новий код має це враховувати.
- **Висновок** (`EmployeePeriod.conclusion`, лише HR): стан залежить від вигорання й залученості. Намір звільнитися на стан **не** впливає і показується поруч. Розбіжність тексту і шкал показується, а не усереднюється.
- **Поради** рахуються під час перегляду з готового `GroupReport` або `EmployeePeriod`, тому не можуть спиратися на те, чого читач не бачить. Зберігається лише порада, з якої створено ініціативу.
- **Ініціативи:** керує HR, керівник лише переглядає свої команди. Значення «до» і «після» не копіюються, а беруться з `AnalyticsService`. Ініціативи не видаляються, а скасовуються; команду з ініціативами видалити не можна. Код `E-…` у текстах відхиляється.
- **PDF:** поради в усіх трьох звітах, висновок в індивідуальному, ініціативи в командному (крім «заплановано» і початих після періоду звіту).
- **Тексти, фрази й короткий зміст** — лише з `VIEW_TEXT_RESPONSES`; у PDF, аудит і журнали вони не потрапляють.
- **Якість аналізу текстів не оцінено.** DEMO-тексти побудовано за темами словника, тому збіг на них нічого не доводить. Потрібні реальні відповіді, розмічені вручну.

### Ключові рішення етапу 8

Повні правила, уточнення й результати — `docs/superpowers/specs/2026-12-08-stage-8-ml-design.md` (погоджено 2026-12-08, уточнення виконавця — §16).

- **Два DEMO-файли.** Звичайний (3 хвилі) для відтоку отримує відмову: за горизонту 6 місяців є лише 27 звільнень в одній хвилі. Для навчання — довгий (`demo.synthetic --long`, 8 хвиль), в окремій базі через `PA_DATA_DIR`.
- **`Survey.terminations_known_until`** — до якої дати відомі всі звільнення. Без неї опитування не використовується для моделі відтоку. Береться з аркуша «Інфо» або її вказує HR у вкладці.
- **Перевірка:** остання хвиля з відомими результатами; кожну людину прогнозує модель, навчена на інших людях і раніших даних. Після оцінювання модель навчається на всіх відомих результатах.
- **Статуси:** DEMO → завжди `demo`. REAL → `rejected` або `draft`; `active` вмикає HR вручну, одна на тип. Модель вигорання з одним переходом активувати не можна.
- **Права:** навчання й метрики — `MANAGE_MODELS` (HR, Admin). Активація, дата звільнень і розрахунок прогнозів потребують ще й `VIEW_PREDICTIONS`, тобто лише HR. У керівника вкладки немає.
- **Файл моделі** відкривається лише після перевірки SHA-256 з бази. Після оновлення scikit-learn, numpy або pandas моделі треба навчити заново.
- **Прогнози** є лише в профілі працівника. У PDF, списки й командні звіти вони **не** потрапляють.
- **Мала перевірка ненадійна:** якщо в перевірній хвилі близько 14 звільнень, випадкова модель проходить критерії приблизно у 8 % випадків (близько 30 звільнень — 1 %). Критерії не змінено, вкладка показує попередження.
- **Якість на реальних людях не оцінено.** Метрики на DEMO описують генератор.

### Ключові рішення етапу 9

- **Варіант «Б» (погоджено 2026-12-09):** адміністратор керує користувачами, копіями й читає журнал. Пороги й методику лише видно, змінюються вони у файлах. Відновлення — командою при зупиненому застосунку. Решта пунктів нижче — рішення виконавця, їх можна змінити.
- **Користувачі** не видаляються, а вимикаються; логін не змінюється. Власну роль змінити й вимкнути себе не можна, тому адміністратор завжди лишається. Зміна ролі скидає `extra_permissions`.
- **Копія** — один зашифрований файл `data/backups/backup_*.pabackup` (Fernet, `PA_BACKUP_KEY`): обидві бази, моделі, manifest із SHA-256. Секретів `.env` у ній немає. Розкладу й видалення старих копій немає.
- **Відновлення** спершу перевіряє копію й оновлює схему в тимчасовій теці, потім замінює дані; у разі збою повертає попередні. Попередні дані лишаються **незашифрованими** в `data/backups/before_restore_*`.
- **Блокування `data/app.lock`** тримають застосунок і відновлення, тому одночасно вони не працюють.
- **Журнал** приховує коди працівників. Вихід із системи не записується.
- **Відомий ризик:** адміністратор може створити HR або змінити йому пароль і так побачити відповіді. Це видно лише в журналі, який читає він сам (`docs/limitations.md`, розділ 3).
- **CSS `.tab-container.visually-hidden`** у `components.py` обходить дефект Gradio: після клавіші Tab вкладки зникали з меню «…». Перевірте після оновлення Gradio.
- **`test_docs.py`** падає, якщо нову колонку, таблицю чи параметр не описано в `docs/data_dictionary.md`.

## 6. Погоджені рішення

- **Дані:** реальних поки немає. Робимо шаблон Excel і генератор DEMO-даних. Реальний файл пізніше підключимо через `config/column_mapping.yaml`.
- **Доступ:** справжній логін. Паролі зберігаються як bcrypt, вхід через Gradio `auth=`, права перевіряються в сервісному шарі.
- **Рівні ризику:** 3 (низький, середній, високий). «Критичний» є в конфігу, але вимкнений.
- **Оточення:** uv + Python 3.12.
- **LLM:** лише локальна open-source модель через Ollama, опційна й вимкнена за замовчуванням (`NullProvider`). У модель передаються тільки агреговані знеособлені дані. Хмарні frontier-моделі з реальними анкетами не використовуються (ТЗ §16.5).
- **Етап 8 (2026-12-08):** довгий DEMO-файл; пороги готовності 100 / 30 / 2 хвилі / 50; горизонт 6 місяців; критерії активації з `config/ml.yaml`; тексти, команда й посада ознаками не є.
- **Етап 7 (2026-12-07):** намір звільнитися не впливає на «стан»; тексти аналізуються під час імпорту, поради — під час перегляду; Ollama відкладено.
- **Опис стану й поради (2026-12-07, для етапу 7):** нове питання про поточний стан, висновок щодо працівника лише для HR, поради за часткою респондентів 30 / 50 / 75 %. Найм — лише «розглянути»; для керівника «більшість» замість «уся команда». Деталі — `docs/PLAN.md` §6.0.

## 7. Що далі

Запланованих етапів більше немає. Нереалізовані вимоги ТЗ і напрями розвитку — `docs/limitations.md`, розділи 4 і 6.

**Потрібно від користувача:**
1. Один раз імпортувати `.xls`, збережений в Excel, якщо цей формат потрібен.
2. Зберегти `PA_BACKUP_KEY` з `.env` окремо від копій: без нього їх не відкрити.

**Стан даних (2026-12-09):** ключ копій є в `.env`; перша копія `data/backups/backup_20261209_125741_ca45e2.pabackup` перевірена. Стару копію бази до видалення тестових опитувань зашифровано тим самим ключем у `data/backups/people_analytics_before_test_purge_20261208_230346.db.enc` (це сирий Fernet-токен файлу `.db`, а не `.pabackup`: команда `restore` його не відкриває, розшифровувати через `Fernet(PA_BACKUP_KEY).decrypt(...)`). Незашифрований оригінал видалено.

**Реальні дані (2026-12-10):** у робочій базі опитування `May_2026` (27) і `November_2026` (26), Операційний департамент, методика v3, звільнення відомі до 2026-11-04. Імпортовано з копій `data/imports/*_v3.xlsx` (у «Інфо» змінено лише `methodology_version`). Копія до перенесення — `backup_20261209_215253_fd6559.pabackup`, після — `backup_20261210_041211_eac5dc.pabackup`.

**Відкладено:** Ollama (`docs/PLAN.md` §6.1); оцінювання аналізу текстів на реальних розмічених відповідях.

### Припущення методики (`v1.yaml` → `assumptions`)

- ✅ **A1–A11 підтверджено користувачем 2026-12-06** для прототипу (це не наукова валідація, її обґрунтовують у методології роботи).
- ✅ **A14, A15** (v3) — підтверджено користувачем 2026-12-09: синонім «з керівником» і варіант «Усе перелічене» без фактора.
- ✅ **A12. Охоплення** — підтверджено користувачем 2026-12-07. Списку штату в даних немає, тому знаменник відновлюється: усі, хто відповідав у цьому або раніших опитуваннях (команда — за останньою анкетою), мінус зафіксовані звільнення. Ті, хто ніколи не відповідав, невідомі, тож охоплення завищене. Для першої хвилі не показується.

## 8. Журнал

- **Етап 0**: ініціалізовано оточення. Чернетку етапу 1, створену до рішення працювати поетапно, видалено з репозиторію, щоб етап 1 почався з чистого аркуша.
- **Етап 1** (гілка `stage-1-methodology`): методика v1, налаштування, кодування відповідей, схема книги Excel, шаблон і генератор DEMO-даних, 69 тестів (покриття 91 %), ruff без зауважень. Перевірено повільний перший імпорт (див. розділ 3). Відхилення від плану: `min_valid_ratio` 0.66 замість 0.67 — користувач погодив (A1 у розділі 7).
- **Етап 2** (гілка `stage-2-db-security`): моделі SQLAlchemy (19 таблиць + `identity_map` в окремому `identity.db`), Alembic з початковою міграцією `0001`, псевдонімізація HMAC, bcrypt-логін і callable для Gradio, `Principal` / права ролей / guard анонімності, аудит із санітизацією, сід демо-користувачів. 142 тести (73 нові), покриття 95 %, ruff без зауважень. Вручну перевірено: `python -m people_analytics.db.seed` (створення та повторний запуск), `alembic current` / `check` / `downgrade base` → `upgrade head`.
  - Доповнення до плану: guard придушує і підгрупу з малим доповненням (захист від віднімання); `MANAGE_MODELS` мають HR і Admin; `SuppressedResult` не показує точний n.
  - Ці рішення ще треба підтвердити в користувача.
- **Етап 3** (гілка `stage-3-import`): читання файлів, валідація, попередній перегляд, політики дублікатів, транзакційний commit, прапорці суперечностей, звіт про помилки в Excel/CSV, міграція `0002`. 228 тестів (86 нових), покриття 96 %, ruff без зауважень. Користувач погодив B1 (варіант «б») і правила обробки помилок 2026-12-06. Вручну перевірено: DEMO-файл (487 рядків, 486 імпортовано, 1 закладений дублікат), повторний імпорт із заміною, `downgrade 0001` → `upgrade head` на базі з даними.
  - Відхилення від плану: за нульового терміну зберігання копія файлу не створюється взагалі, а не видаляється після імпорту. Нових залежностей немає: замість `defusedxml` файли з `DOCTYPE` відхиляються.
- **Етап 4** (гілка `stage-4-analytics`): індекси, рівні ризику, фактори, динаміка, аналітика працівника, команди й організації, розрахунок під час імпорту. 325 тестів (97 нових), покриття 97 %, ruff без зауважень. Міграцій і нових залежностей немає. На DEMO-файлі: імпорт із розрахунком ~2 с, звіт організації ~0.2 с; середнє вигорання звірено з незалежним розрахунком із рядків файлу.
  - Погоджено 2026-12-06: A2–A11; жовтий колір для вигорання 70 → 73 (приклад у ТЗ §8.3 суперечить правилу); формула зміни складу; неповна залученість входить у середнє; обмеження для менеджера.
  - Додано понад погоджене: менеджер не бачить розподілу, якщо вся команда на одному рівні ризику, і не бачить похідного фактора, коли розподіл приховано.
  - Додатковий модуль `aggregation.py` відокремлює обчислення по групах від запитів до БД.
- **Етап 5** (гілка `stage-5-ui`): застосунок Gradio з входом, 9 вкладок за ролями, імпорт через UI, графіки, профіль з відповідями. 376 тестів (51 новий), покриття 96 %, ruff без зауважень. Міграцій і нових залежностей немає.
  - Перевірено в Chrome на окремій базі з DEMO-файлом: `hr_demo` (імпорт, звіт про помилки, повторний імпорт із заміною, усі вкладки, перехід з ризиків до профілю, зміна періоду й фільтрів), `manager_demo` (лише свої команди, «Юридичний відділ» придушено, ID на сторінці немає, файл БД не віддається), `admin_demo` (без аналітики). Запитів до зовнішніх адрес не було.
  - Доповнення до плану: модулі `server.py`, `context.py`, `base.py`, `charts.py`; дві вкладки ризиків будує один клас; `settings_tab.py` відкладено.
- **Етап 6** (гілка `stage-6-reports`): командний, організаційний та індивідуальний PDF-звіти, вкладка «Формування звітів», спільний модуль `presentation.py`. 398 тестів (22 нові), покриття 97 %, ruff без зауважень. Міграцій і нових залежностей немає.
  - Перевірено: вигляд сторінок PDF на DEMO-даних; на запущеному сервері через HTTP — вхід, формування й завантаження під `manager_demo` і `hr_demo`, відмова для малої команди, недоступність файлу без входу.
  - **Не перевірено:** саму вкладку в браузері не відкривали (інструментів браузера в сесії не було).
  - Доповнення до плану: пакет `reports/` відокремлює верстку від прав і даних.
- **Етап 7** (гілка `stage-7-nlp`): методика v2, аналіз текстів за словником, висновок щодо працівника, поради, HR-ініціативи, дві нові вкладки, нові розділи PDF, міграція `0003`. 566 тестів (168 нових), покриття 97 %, ruff без зауважень. Нових залежностей немає.
  - Перевірено в Chrome на окремій базі з DEMO-файлом v2: `hr_demo` (імпорт, поради, ініціатива з поради та нова, відмова без дати завершення, профіль, вкладка «Формування звітів», яку на етапі 6 не відкривали) і `manager_demo` (поради й ініціативи лише своєї команди, без форми й кодів). Вигляд PDF переглянуто.
  - Копію наявної бази оновлено до `0003`: усі 395 анкет збережено, 734 тексти проаналізовано за 0,6 с.
  - Відхилення від плану: показники ініціативи — JSON-список, а не таблиця; читання бібліотеки порад — окремий модуль `recommendation_config.py`.
  - Рев'ю робив сам виконавець, незалежного не було.
- **Етап 8** (гілка `stage-8-ml`): моделі відтоку й вигорання, готовність даних, довгий DEMO-файл, вкладка «Моделі», прогноз у профілі, міграція `0004`. 674 тестів (108 нових), покриття 97 %, ruff без зауважень. Нових залежностей немає.
  - Перевірено в Chrome на окремій базі з довгим DEMO-файлом: `hr_demo` (навчання відтоку, метрики, калібрування, прогнози, профіль), `admin_demo` (навчання вигорання, без дати звільнень і прогнозів), `manager_demo` (вкладки немає). Активацію й відмову через брак даних перевірено лише тестами.
  - З робочої бази з дозволу користувача видалено тестові опитування `2026-Q2` і `2026-Q4` (169 працівників). Копія: `data/backups/people_analytics_before_test_purge_20261208_230346.db`. Лишилися дві ініціативи; базове опитування «Робота з асертивністю» тепер порожнє.
  - Рев'ю робив сам виконавець, незалежного не було.
- **Етап 9** (гілка `stage-9-final`): вкладка «Налаштування», резервне копіювання й відновлення, блокування другого екземпляра, шість документів, новий README. 754 тестів (80 нових), покриття 97 %, ruff без зауважень. Міграцій і нових залежностей немає.
  - Перевірено на окремій базі: у Chrome — `admin_demo`, `hr_demo` і новий менеджер; командою — відновлення. Подробиці, вимірювання й перелік неперевіреного — `docs/testing.md`.
  - Робочу базу й `.env` не змінювали.
  - Рев'ю робив сам виконавець, незалежного не було.
- **Обслуговування 2026-12-09** (без етапу): у `.env` додано `PA_BACKUP_KEY`, створено й перевірено першу копію; стару незашифровану копію бази зашифровано (`.db.enc`), оригінал видалено. Код не змінювали.
- **Методика v3 (2026-12-09, без етапу):** перший реальний імпорт показав 10 нерозпізнаних відповідей B7_Q4. Додано `aliases` у варіанти шкал (`methodology.py`, перевірка конфліктів назв), `config/methodology/v3.yaml`, активна версія v3, тести й документи оновлено.
- **Перенесення реальних опитувань на v3 (2026-12-10, з дозволу користувача):** перед цим копія бази; опитування `May_2026` і `November_2026` (53 анкети, 29 працівників) видалено й переімпортовано з копій файлів з `methodology_version = v3` — B7_Q4 тепер без нерозпізнаних відповідей. Дату «звільнення відомі до 2026-11-04» відновлено через `ModelService.set_known_until`. Пораду № 3 (джерело ініціативи № 4) повернуто з копії й знову прив'язано до ініціативи. У журналі аудиту — записи 44–47. Код не змінювали.
