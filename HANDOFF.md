# HANDOFF — передача контексту між чатами

> Цей файл — єдине джерело актуального стану проєкту для нового чату.
> Його оновлюють **в кінці кожного етапу** і комітять разом з етапом.

**Останнє оновлення:** 2026-12-06 · **Поточний стан:** етап 2 завершено · **Наступний:** етап 3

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
  - `uv run pytest` — тести;
  - `uv run ruff check .` — лінтер.
- **Повільний перший імпорт (з'ясовано на етапі 1):** найперший імпорт важких бібліотек триває ~110 с, майже весь час іде на `sklearn` (scipy; ймовірно, антивірус і кеш байткоду). Повторний імпорт — ~4 с. Нічого не зависає. Якщо після оновлення залежностей перший запуск знову довгий, просто дочекайтеся його (тайм-аут команди ≥ 3 хв).
- У Git Bash кирилиця у виводі консолі може відображатися «кракозябрами» — це кодування консолі, а не файлів. У PowerShell вивід коректний.

## 4. Статус етапів (деталі в `docs/PLAN.md` §7)

| # | Етап | Статус |
|---|---|---|
| 0 | Оточення: uv, Python 3.12, залежності, `.gitignore`, `.env.example` | ✅ готово |
| 1 | Методика й дані: `config/methodology/v1.yaml`, `methodology.py`, шаблон Excel, генератор DEMO-даних, тести | ✅ готово |
| 2 | БД (SQLAlchemy + Alembic) і безпека (bcrypt, HMAC, Principal, access_control, аудит) | ✅ готово |
| 3 | Імпорт: parse → validate → preview → дублікати → транзакційний commit | ⏭ наступний |
| 4 | Аналітичне ядро: метрики, ризики, фактори, динаміка, суперечності | — |
| 5 | UI Gradio з логіном і вкладками за ролями | — |
| 6 | PDF-звіти (ReportLab + DejaVu Sans) | — |
| 7 | NLP + рекомендації + HR-ініціативи (+ опційно Ollama) | — |
| 8 | ML: readiness, dataset, train/evaluate/explain | — |
| 9 | Документація і фінальне тестування | — |

MVP — етапи 0–6.

## 5. Що є в репозиторії зараз

```
pyproject.toml, uv.lock, .gitignore, .env.example   # з етапу 0 (стек, ruff line 100, pytest)
alembic.ini                       # CLI Alembic (URL береться з settings, не з ini)
config/methodology/v1.yaml        # методика v1: шкали, метадані блоку 1, 43 питання, індекси,
                                  # рівні ризику, problem_threshold, динаміка, 15 факторів,
                                  # index_factor_map, список припущень A1–A11
src/people_analytics/
  settings.py                     # Settings (pydantic-settings, PA_*), get_settings();
                                  # шляхи data/{database,imports,exports,backups,models}, methodology_path,
                                  # database_path, identity_database_path, demo_*_password
  methodology.py                  # load_methodology / parse_methodology / get_methodology (кеш);
                                  # валідація (MethodologyError зі списком усіх помилок);
                                  # Methodology.encode / encode_choices / choice_factors /
                                  # risk_level / item_set_hash; EncodingError; is_blank, normalize_label
  data_schema.py                  # аркуші книги, ColumnSpec/SheetSpec, response_columns (з методики),
                                  # retro_columns, termination_columns, reference_lists, enum-и
                                  # DATE_PRECISION, RETRO_OUTCOMES, TERMINATION_TYPES, ключі «Інфо»
  demo/synthetic.py               # DemoGenerator → DemoDataset; build_workbook (шаблон або DEMO);
                                  # write_template, write_demo; CLI main()
  db/base.py                      # Base / IdentityBase (окремі metadata), naming convention, utcnow,
                                  # str_enum (VARCHAR + CHECK), enum-и: Role, MetricStatus, DatePrecision,
                                  # EventSource, EventOutcome, TerminationType, ModelStatus, ImportStatus,
                                  # DatasetType, InitiativeStatus, Recommendation*, FlagSeverity
  db/models.py                    # 19 таблиць аналітичної БД + IdentityMap (identity.db)
  db/session.py                   # create_db_engine (PRAGMA foreign_keys=ON), init_database → Database
                                  # (обидві БД, alembic upgrade head), session_scope, upgrade_database
  db/repositories.py              # UserRepository, TeamRepository (list_visible), MethodologyRepository
                                  # (register, незмінність версії), IdentityRepository (VIEW_IDENTITY + аудит)
  db/seed.py                      # seed_demo / CLI: методика v1, 6 DEMO-команд, hr/manager/admin_demo
  db/migrations/                  # env.py, script.py.mako, versions/0001_initial_schema.py
  security/pseudonymization.py    # Pseudonymizer (HMAC-SHA256 → "E-" + 20 hex), InsecureSecretError,
                                  # get_pseudonymizer(settings, demo=...)
  security/auth.py                # hash_password / verify_password (bcrypt, 8 символів…72 байти),
                                  # authenticate → Principal | None, load_principal, make_gradio_auth
  security/access_control.py      # Permission, ROLE_PERMISSIONS, Principal, require / requires /
                                  # require_team / visible_team_ids / restrict_team_filter,
                                  # anonymity_guard / is_suppressed / SuppressedResult / count_respondents
  security/audit.py               # AuditAction, record / record_for, sanitize_details
tests/conftest.py                 # settings/db/session у tmp_path, fast_hash (bcrypt rounds=4)
tests/test_smoke.py, test_methodology.py, test_synthetic.py, test_db.py, test_permissions.py
                                  # 142 тести, покриття 95 %
docs/TZ.md, docs/PLAN.md, HANDOFF.md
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

## 6. Погоджені рішення

- **Дані:** реальних поки немає. Робимо шаблон Excel і генератор DEMO-даних. Реальний файл пізніше підключимо через `config/column_mapping.yaml`.
- **Доступ:** справжній логін. Паролі зберігаються як bcrypt, вхід через Gradio `auth=`, права перевіряються в сервісному шарі.
- **Рівні ризику:** 3 (низький, середній, високий). «Критичний» є в конфігу, але вимкнений.
- **Оточення:** uv + Python 3.12.
- **LLM:** лише локальна open-source модель через Ollama, опційна й вимкнена за замовчуванням (`NullProvider`). У модель передаються тільки агреговані знеособлені дані. Хмарні frontier-моделі з реальними анкетами не використовуються (ТЗ §16.5).

## 7. Етап 3 — що зробити (критерії готовності)

Деталі — `docs/PLAN.md` §7 п. 3, вимоги — ТЗ §4.1, §6.1–6.2, §16.6, §20.1. Сервіси кладемо в `src/people_analytics/services/` (`import_service.py`, `validation_service.py`).

1. **Читання файлу** (`.xlsx` через openpyxl `read_only=True`, без макросів; `.xls` — xlrd; `.csv` — опційно):
   - перевірка розширення **і** фактичного формату за magic bytes (`PK` / OLE);
   - ліміт `settings.max_upload_mb`;
   - файл копіюється лише в `settings.imports_dir` під згенерованим іменем, довільних шляхів немає;
   - SHA-256 файлу зберігається в `ImportLog.file_sha256`.
2. **Валідація** за `data_schema` і методикою (`Methodology.encode` / `encode_choices`):
   - критичні та некритичні помилки (ТЗ §4.1.2); кожна має рядок, колонку, значення, опис і пораду;
   - відсутні або зайві колонки, типи, дати, шкали, порожні рядки, некоректні символи;
   - DEMO / REAL — з аркуша «Інфо» (`dataset_type`); перевірка `methodology_version` і `item_set_hash` файлу проти БД;
   - **звіт про помилки** експортується в Excel або CSV.
3. **Preview**: до commit у БД нічого не пишеться. Показуються кількість рядків, помилки, дублікати й суперечності.
4. **Дублікати** (ТЗ §4.1.3): ключ — працівник + `survey_id` + дата. Політики `cancel` / `skip` / `replace`; `replace` — лише з явним підтвердженням і з записом у журнал (`ImportLog.details` + `AuditLog`). Повторний імпорт того самого файлу (за SHA-256) без підтвердження — критична помилка.
5. **Commit в одній транзакції**:
   - `Team` (нормалізація назв), `Employee`, `Survey`, `Submission` (з `team_id_snapshot`), `SurveyResponse` (порожні відповіді не пишемо), `AttritionEvent` (ретро + звільнення);
   - `ConsistencyFlag` для суперечностей ТЗ §6.2 (у DEMO закладені: 3× «не думав» + активний пошук, 2× «вирішив піти» + B7_Q2 = 5, 1× різні команди в одному опитуванні, 1× звільнення раніше події). Відповіді не змінюються;
   - `ImportLog` (статус, лічильники) і `AuditLog` (`IMPORT`);
   - будь-яка помилка → rollback, БД не пошкоджено.
6. **Права:** імпорт лише з `Permission.IMPORT_DATA` (HR). Менеджер і адмін отримують `PermissionDenied`.
7. **Тести** `tests/test_import.py` (ТЗ §20.1):
   - коректний файл (DEMO з генератора), порожній файл, файл без обов'язкових колонок, неправильні типи;
   - дублікати (усі три політики), пропуски, неправильні дати, некоректні шкальні значення;
   - великий файл (ліміт розміру), повторний імпорт;
   - підроблене розширення (не той magic);
   - rollback при помилці посеред commit.

**Відкрите питання до етапу 3 (спитати користувача до написання імпорту, ТЗ §25.2):**

- **B1.** Колонка `employee_id` у шаблоні названа «Псевдонімізований ID». Варіанти:
  - (а) зберігати її як є в `Employee.pseudonymous_id`;
  - (б) додатково пропускати через `Pseudonymizer` (HMAC). Тоді навіть табельні номери з HR-системи в БД не потраплять, але для REAL-даних знадобиться надійний `PA_PSEUDONYM_SECRET`, а зміна секрету «розірве» історію.

  Пропозиція — (б): для DEMO із `demo=True`, для REAL з обов'язковим секретом.

### Припущення (позначені в `v1.yaml` → `assumptions`; A1 підтверджено, решта відкриті й потребують підтвердження до етапу 4)

- ✅ **A1. `min_valid_ratio = 0.66` — підтверджено користувачем 2026-12-06** (замість 0.67 з попереднього плану): при 0.67 індекс із трьох пунктів (team, intent) вимагав би 3 з 3, бо 2/3 = 0.666… < 0.67. Значення 0.66 відповідає задуму «≈ 2/3». Для двопунктових індексів (recovery, compensation) в обох варіантах потрібні обидві відповіді.
- A2. Рівні ваги залученості: 6 доменів (task, workload, manager, team, compensation, development) по ≈ 1/6. «Робочий баланс» із ТЗ §7.3 представлено доменом workload; recovery до engagement не входить.
- A3. Ваги наміру: B7_Q1 0.4, B7_Q2 (зворотно) 0.3, B7_Q3 0.3.
- A4. `problem_threshold = 50`. A5. Поріг зміни складу респондентів — 50 %.
- A6. B2_Q6 → development. A7. Recovery = B3_Q5 + B3_Q6, Workload = B3_Q1…Q4.
- A8. Межі рівнів ризику технічні. A9. Engagement при ≥ 4 з 6 доменів, статус `unreliable`.
- A10. B7_Q5 — той самий перелік варіантів, що в B7_Q4, але один вибір.
- A11. Довідник рівнів посади: Junior / Middle / Senior / Lead / Manager.

## 8. Журнал

- **Етап 0**: ініціалізовано оточення. Чернетку етапу 1, створену до рішення працювати поетапно, видалено з репозиторію, щоб етап 1 почався з чистого аркуша.
- **Етап 1** (гілка `stage-1-methodology`): методика v1, налаштування, кодування відповідей, схема книги Excel, шаблон і генератор DEMO-даних, 69 тестів (покриття 91 %), ruff без зауважень. Перевірено повільний перший імпорт (див. розділ 3). Відхилення від плану: `min_valid_ratio` 0.66 замість 0.67 — користувач погодив (A1 у розділі 7).
- **Етап 2** (гілка `stage-2-db-security`): моделі SQLAlchemy (19 таблиць + `identity_map` в окремому `identity.db`), Alembic з початковою міграцією `0001`, псевдонімізація HMAC, bcrypt-логін і callable для Gradio, `Principal` / права ролей / guard анонімності, аудит із санітизацією, сід демо-користувачів. 142 тести (73 нові), покриття 95 %, ruff без зауважень. Вручну перевірено: `python -m people_analytics.db.seed` (створення та повторний запуск), `alembic current` / `check` / `downgrade base` → `upgrade head`.
  - Доповнення до плану: guard придушує і підгрупу з малим доповненням (захист від віднімання); `MANAGE_MODELS` мають HR і Admin; `SuppressedResult` не показує точний n.
  - Ці рішення ще треба підтвердити в користувача.
