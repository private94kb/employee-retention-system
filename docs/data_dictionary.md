# Словник даних

Описує файл імпорту, таблиці бази даних і параметри запуску. Формули показників — у [methodology.md](methodology.md). Повноту словника перевіряє `tests/test_docs.py`.

## 1. Файл Excel

Порожній шаблон: `uv run python -m people_analytics.demo.synthetic --template-only`. Заголовки колонок — це коди з таблиць нижче. Їхні пояснення є на аркуші «Довідник» і в коментарях до заголовків.

| Аркуш | Один рядок — це |
|---|---|
| Відповіді | одна анкета одного працівника в одному опитуванні |
| Ретроспективні події | минулий момент, коли людина хотіла звільнитися |
| Звільнення | фактичне звільнення |
| Довідник | описи колонок і дозволені значення |
| Інфо | тип даних (`dataset_type`: DEMO, REAL або TEMPLATE), версія методики, дата, до якої відомі всі звільнення |

CSV містить лише аркуш «Відповіді» (UTF-8 або Windows-1251).

### 1.1. Відповіді: загальна інформація

| Код | Зміст | Обов'язковість |
|---|---|---|
| `employee_id` | ID працівника; у базу потрапляє лише псевдонім | обов'язково |
| `team` | команда або відділ | обов'язково |
| `survey_date` | дата опитування | обов'язково |
| `survey_id` | код опитування, однаковий для всієї хвилі | обов'язково |
| `position` | посада | бажано |
| `tenure_years` | стаж у роках, 0–60 | бажано |
| `role_changed_3m` | чи змінювалася роль за останні 3 місяці: так / ні | бажано |
| `job_level` | рівень: Junior, Middle, Senior, Lead, Manager | за бажанням |
| `comp_changed_6_12m` | чи змінювалася компенсація за 6–12 місяців: так / ні / не хочу відповідати | за бажанням |

### 1.2. Відповіді: питання

Варіант можна записати підписом, кодом або порядковим номером. Порожня клітинка — це пропуск, а не 0.

| Коди | Тема | Шкала |
|---|---|---|
| `B2_Q1` `B2_Q2` `B2_Q3` `B2_Q4` `B2_Q5` `B2_Q6` | робота та залученість | згода 1–5 |
| `B3_Q1` `B3_Q2` `B3_Q3` `B3_Q4` `B3_Q5` `B3_Q6` | навантаження й відновлення | згода 1–5 |
| `B4_Q1` `B4_Q2` `B4_Q3` `B4_Q4` | менеджер | згода 1–5 |
| `B4_Q5` `B4_Q6` `B4_Q7` | команда | згода 1–5 |
| `B5_Q1` `B5_Q2` | компенсація | згода 1–5 |
| `B5_Q3` `B5_Q4` `B5_Q5` `B5_Q6` | розвиток | згода 1–5 |
| `B6_Q1` `B6_Q2` `B6_Q3` `B6_Q4` `B6_Q5` | емоційний стан | від «ніколи» до «майже завжди» |
| `B7_Q1` | думки про звільнення за 3 місяці | 5 варіантів |
| `B7_Q2` | імовірність залишитися на 6 місяців | 1–5 |
| `B7_Q3` | пошук іншої роботи | 5 варіантів |
| `B7_Q4` | що вплинуло б на рішення залишитися | до 3 варіантів через `; `; з v3 також «Усе перелічене» |
| `B7_Q5` | головний фактор | 1 варіант |
| `B7_Q5_COMMENT` | пояснення до `B7_Q5` | текст |
| `OPEN_1` `OPEN_2` `OPEN_3` `OPEN_4` `OPEN_5` `OPEN_6` `OPEN_7` | минулі ситуації та бажані зміни | текст |
| `OPEN_8` | поточний стан (з методики v2) | текст |

Точні формулювання — у `config/methodology/v3.yaml`, розділ `questions`.

### 1.3. Ретроспективні події

| Код | Зміст | Обов'язковість |
|---|---|---|
| `employee_id` | ID працівника | обов'язково |
| `response_date` | коли людина розповіла про подію | обов'язково |
| `event_date` | дата або початок періоду події | обов'язково |
| `event_date_precision` | точність цієї дати | обов'язково |
| `primary_factor` | головна причина | бажано |
| `outcome` | залишився чи звільнився | бажано |
| `additional_factors` | додаткові причини через `; ` | за бажанням |
| `intention_level` | сила наміру, 1–5 | за бажанням |
| `decided_to_leave` | чи було прийнято рішення | за бажанням |
| `actual_termination_date` | фактична дата звільнення | за бажанням |
| `final_decision_factor` | що вплинуло на остаточне рішення | за бажанням |
| `situation_changed` | чи змінилася ситуація | за бажанням |

### 1.4. Звільнення

| Код | Зміст | Обов'язковість |
|---|---|---|
| `employee_id` | ID працівника | обов'язково |
| `termination_date` | дата звільнення | обов'язково |
| `termination_type` | за власним бажанням, з ініціативи компанії тощо; без типу запис не придатний для моделі відтоку | бажано |
| `team` | команда на момент звільнення | бажано |

## 2. База даних

SQLite, два файли в `data/database`:
- `people_analytics.db` — уся аналітика, люди лише під псевдонімами;
- `identity.db` — відповідність псевдоніма й особи. Імпорт її не заповнює, доступ потребує окремого права.

Первинний ключ кожної таблиці — `id`, крім `user_teams`. Час зберігається в UTC. Поле `created_at` — коли створено запис. Схемою керують міграції Alembic.

### 2.1. Люди, команди, доступ

**`employees`** — працівник. `pseudonymous_id` (псевдонім `E-…`), `team_id`, `position`, `job_level`, `tenure_years` (поточні, з найновішої анкети), `hire_date`, `active` (чи працює), `is_demo`, `created_at`.

**`teams`** — команда. `name`, `department`, `manager_user_id`, `active`, `created_at`. Доступ менеджера визначає `user_teams`, а не `manager_user_id`.

**`users`** — користувач системи. `username`, `password_hash` (bcrypt), `role` (hr, manager, admin), `extra_permissions` (права понад роль), `active`, `created_at`, `last_login_at`.

**`user_teams`** — команди менеджера. `user_id`, `team_id`.

**`audit_log`** — журнал дій. `occurred_at`, `user_id`, `username`, `action`, `success`, `target_type`, `target_id`, `details`. Без паролів і текстів відповідей.

**`identity_map`** (у `identity.db`) — `pseudonymous_id`, `full_name`, `external_ref`, `created_at`.

### 2.2. Анкета й відповіді

**`methodology_versions`** — зареєстрована методика. `version`, `title`, `status`, `yaml_snapshot` (повний текст на момент реєстрації), `item_set_hash` (хеш анкети), `index_hashes` (хеш кожного індексу, за ним визначається порівнюваність), `loaded_at`.

**`questions`** — питання версії. `methodology_version_id`, `code`, `block`, `text`, `scale_id`, `scale_type`, `reverse`, `domains` (індекси, куди входить питання).

**`surveys`** — опитування. `code` (це `survey_id` з Excel), `name`, `period`, `survey_date`, `methodology_version_id`, `is_demo`, `terminations_known_until` (до якої дати відомі всі звільнення), `created_at`.

**`submissions`** — анкета: один працівник в одному опитуванні. `employee_id`, `survey_id`, `team_id_snapshot`, `position_snapshot`, `job_level_snapshot`, `tenure_years_snapshot` (стан на момент опитування), `context` (решта загальної інформації), `submitted_at`, `import_id`, `created_at`.

**`survey_responses`** — відповідь на питання. `submission_id`, `question_id`, `numeric_value` (як у файлі), `score` (0–100), `answer_category` (код варіанта), `choices` (коди кількох варіантів), `text_value`. Пропущена відповідь не має рядка.

**`attrition_events`** — ретроспективна подія або звільнення. `employee_id`, `source_type` (retrospective чи hris), `event_type`, `event_date`, `event_date_precision`, `response_date`, `intention_level`, `decided_to_leave`, `primary_factor`, `additional_factors`, `outcome`, `actual_termination_date`, `termination_type`, `final_decision_factor`, `situation_changed`, `survey_id`, `import_id`, `created_at`.

**`consistency_flags`** — суперечність у відповідях, яку варто перевірити. `submission_id` або `event_id`, `rule_code`, `severity`, `message`, `question_codes`, `created_at`.

**`import_logs`** — історія імпортів. `file_name`, `stored_path`, `file_sha256`, `dataset_type`, `imported_by`, `imported_at`, `total_rows`, `successful_rows`, `failed_rows`, `status`, `duplicate_policy`, `details`.

### 2.3. Результати

**`employee_metrics`** — індекс за анкетою. `submission_id`, `employee_id`, `survey_id`, `metric_name`, `value` (0–100 або порожньо), `status` (достатньо даних, ненадійно, недостатньо), `n_valid` і `n_total` (використано питань / усього), `calculation_version`, `item_set_hash`, `calculated_at`.

**`text_analyses`** — аналіз відкритої відповіді. `response_id`, `algorithm_version`, `language`, `sentiment`, `key_phrases`, `needs_review`, `created_at`.

**`text_classifications`** — фактор, знайдений у тексті. `analysis_id`, `factor`, `confidence` (впевненість правил, а не ймовірність), `is_primary`, `needs_review`.

**`model_versions`** — навчена модель. `name`, `model_type`, `algorithm`, `status`, `training_date`, `training_dataset_version`, `dataset_hash`, `metrics`, `parameters`, `artifact_path`, `artifact_sha256`, `created_by`.

**`predictions`** — прогноз щодо працівника. `employee_id`, `team_id` (не використовується), `survey_id`, `prediction_type`, `probability` (відтік), `predicted_value` (вигорання), `risk_level`, `horizon_months`, `model_version_id`, `feature_snapshot_date`, `reliability_status`, `explanation`, `created_at`.

**`hr_initiatives`** — HR-ініціатива. `title`, `description`, `team_id` (порожньо — уся організація), `owner_user_id`, `start_date`, `planned_end_date`, `end_date`, `status`, `metrics` (пов'язані показники), `result_comment`, `is_demo`, `baseline_survey_id`, `follow_up_survey_id`, `recommendation_id`, `created_by`, `created_at`. Значення «до» і «після» не зберігаються, а щоразу беруться з аналітики.

**`recommendations`** — порада, з якої створено ініціативу (решта порад рахується під час перегляду). `scope`, `employee_id`, `team_id`, `survey_id`, `factor`, `problem`, `data_basis`, `action`, `expected_result`, `responsible_role`, `timeframe`, `verification`, `priority`, `source`, `generator_version`, `created_at`.

## 3. Параметри запуску (`.env`)

| Параметр | Типово | Зміст |
|---|---|---|
| `PA_PSEUDONYM_SECRET` | `change-me` | секрет псевдонімізації, від 32 символів. Без нього реальні дані не імпортуються. Після зміни нові анкети не зв'яжуться зі старими |
| `PA_BACKUP_KEY` | порожньо | ключ шифрування резервних копій; без нього копії не створюються |
| `PA_DATA_DIR` | `data` | тека з базами, моделями, копіями та журналом помилок |
| `PA_CONFIG_DIR` | `config` | тека з методикою, словником і правилами |
| `PA_METHODOLOGY_VERSION` | `v3` | активна методика |
| `PA_MIN_GROUP_SIZE` | `5` | найменша група для показу результатів; менше за значення в методиці не діє |
| `PA_MAX_UPLOAD_MB` | `20` | найбільший файл імпорту |
| `PA_IMPORT_RETENTION_DAYS` | `0` | скільки днів зберігати копії імпортованих файлів; 0 — не зберігати |
| `PA_DEMO_HR_PASSWORD`, `PA_DEMO_MANAGER_PASSWORD`, `PA_DEMO_ADMIN_PASSWORD` | порожньо | паролі демо-користувачів; порожні генеруються й показуються один раз |
| `PA_LLM_PROVIDER`, `PA_OLLAMA_URL`, `PA_OLLAMA_MODEL` | `none` | зарезервовано, зараз не використовується |
