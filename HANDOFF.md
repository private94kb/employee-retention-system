# HANDOFF — передача контексту між чатами

> Цей файл — єдине джерело актуального стану проєкту для нового чату.
> Його оновлюють **в кінці кожного етапу** і комітять разом з етапом.

**Останнє оновлення:** 2026-12-06 · **Поточний стан:** етап 1 завершено · **Наступний:** етап 2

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
| 2 | БД (SQLAlchemy + Alembic) і безпека (bcrypt, HMAC, Principal, access_control, аудит) | ⏭ наступний |
| 3 | Імпорт: parse → validate → preview → дублікати → транзакційний commit | — |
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
config/methodology/v1.yaml        # методика v1: шкали, метадані блоку 1, 43 питання, індекси,
                                  # рівні ризику, problem_threshold, динаміка, 15 факторів,
                                  # index_factor_map, список припущень A1–A11
src/people_analytics/
  settings.py                     # Settings (pydantic-settings, PA_*), get_settings();
                                  # шляхи data/{database,imports,exports,backups,models}, methodology_path
  methodology.py                  # load_methodology / parse_methodology / get_methodology (кеш);
                                  # валідація (MethodologyError зі списком усіх помилок);
                                  # Methodology.encode / encode_choices / choice_factors /
                                  # risk_level / item_set_hash; EncodingError; is_blank, normalize_label
  data_schema.py                  # аркуші книги, ColumnSpec/SheetSpec, response_columns (з методики),
                                  # retro_columns, termination_columns, reference_lists, enum-и
                                  # DATE_PRECISION, RETRO_OUTCOMES, TERMINATION_TYPES, ключі «Інфо»
  demo/synthetic.py               # DemoGenerator → DemoDataset; build_workbook (шаблон або DEMO);
                                  # write_template, write_demo; CLI main()
tests/test_smoke.py, test_methodology.py, test_synthetic.py   # 69 тестів, покриття 91 %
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

## 6. Погоджені рішення

- **Дані:** реальних поки немає. Робимо шаблон Excel і генератор DEMO-даних. Реальний файл пізніше підключимо через `config/column_mapping.yaml`.
- **Доступ:** справжній логін. Паролі зберігаються як bcrypt, вхід через Gradio `auth=`, права перевіряються в сервісному шарі.
- **Рівні ризику:** 3 (низький, середній, високий). «Критичний» є в конфігу, але вимкнений.
- **Оточення:** uv + Python 3.12.
- **LLM:** лише локальна open-source модель через Ollama, опційна й вимкнена за замовчуванням (`NullProvider`). У модель передаються тільки агреговані знеособлені дані. Хмарні frontier-моделі з реальними анкетами не використовуються (ТЗ §16.5).

## 7. Етап 2 — що зробити (критерії готовності)

Деталі — `docs/PLAN.md` §2–3 і §7, вимоги — ТЗ §15, §16.

1. **Моделі SQLAlchemy 2.0** (`src/people_analytics/db/{base.py, models.py, session.py, repositories.py}`) за PLAN §3:
   - `Employee`, `Team`, `User` (role, password_hash, M2M `user_teams`), `Survey` (methodology_version), `MethodologyVersion` (version, yaml_snapshot, item_set_hash);
   - `Question`, `Submission` (employee_id, survey_id, **team_id_snapshot**, submitted_at, import_id; UNIQUE(employee_id, survey_id));
   - `SurveyResponse` у довгому форматі (submission_id, question_id, numeric_value, text_value, answer_category);
   - `AttritionEvent` (event_date + event_date_precision, source_type, outcome, actual_termination_date; дати події, відповіді й звільнення окремо);
   - `EmployeeMetric` (value | NULL, status ok/insufficient/unreliable, n_valid/n_total, calculation_version), `Prediction`, `ModelVersion`, `TextClassification`, `ConsistencyFlag`, `HRInitiative`, `Recommendation`, `ImportLog`, `AuditLog` (без паролів і текстів відповідей);
   - `IdentityMap` — в окремому файлі `identity.db`.
2. **Alembic** (`src/people_analytics/db/migrations/`): початкова міграція; створення БД у `settings.database_dir`.
3. **Безпека** (`src/people_analytics/security/`):
   - `pseudonymization.py` — HMAC-SHA256 із `PA_PSEUDONYM_SECRET` (не простий хеш ПІБ, ТЗ §16.2); відмова працювати з секретом `change-me` поза DEMO/тестами;
   - `auth.py` — bcrypt-хешування, перевірка пароля, callable для Gradio `auth=`;
   - `access_control.py` — `Principal` (user_id, role, team_ids, permissions), `Permission`, `require()`, `PermissionDenied`, `anonymity_guard` (n < `min_group_size` → `SuppressedResult`); права ролей HR / Manager / Admin за ТЗ §1.3, §16.3; `VIEW_IDENTITY` адміну автоматично не дається;
   - `audit.py` — запис дій в `AuditLog`.
4. **Сід демо-користувачів** (`hr_demo`, `manager_demo`, `admin_demo`) з паролями з `.env` або згенерованими й показаними один раз. Не комітити паролі.
5. **Тести** `tests/test_permissions.py` (і за потреби `test_db.py`):
   - менеджер не отримує індивідуальних даних (`PermissionDenied`);
   - менеджер бачить лише свої команди;
   - guard придушує групи < 5, у тому числі після фільтрації;
   - адмін без `VIEW_IDENTITY` не читає `IdentityMap`;
   - HMAC стабільний для того самого секрету і різний для різних секретів;
   - bcrypt-хеш не дорівнює паролю, перевірка проходить і не проходить;
   - UNIQUE(employee_id, survey_id) спрацьовує;
   - в `AuditLog` немає паролів.

Імпорт Excel у БД — це етап 3, а не 2.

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
