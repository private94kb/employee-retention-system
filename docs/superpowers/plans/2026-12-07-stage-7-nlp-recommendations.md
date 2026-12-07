# Stage 7: NLP, Recommendations, HR Initiatives — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Explain survey results from open answers, suggest actions, and track HR initiatives before/after.

**Architecture:** Texts are analysed by a pure dictionary function and stored in the import transaction. Recommendations and conclusions are pure functions over the DTOs that `AnalyticsService` already returns, so access rules and anonymity are inherited. Initiatives store dates and metric codes; values are read live from `AnalyticsService`.

**Tech Stack:** Python 3.12, pymorphy3 (already a dependency), SQLAlchemy 2 + Alembic, Gradio 5, ReportLab.

**Spec:** `docs/superpowers/specs/2026-12-07-stage-7-nlp-recommendations-design.md` (section numbers below refer to it)

## Global Constraints

- No new dependencies, no network, no LLM.
- `config/methodology/v1.yaml` must not change. Texts never change indices or risk levels.
- UI and documents in Ukrainian; code comments in English. User-facing wording: «пов'язано», never «спричинило».
- Thresholds live in YAML: confidence 0.6; tiers 30 / 50 / 75 (lower bound inclusive); top 5 for groups, top 3 for employees.
- Quotes, key phrases, summaries: only with `VIEW_TEXT_RESPONSES`; never in PDF, audit or logs.
- **One commit for the whole stage, made in Task 10. The user pushes.** Branch: `stage-7-nlp`.
- Tests: `.venv/Scripts/python -m pytest <file>`; linter: `.venv/Scripts/ruff check .`

## Review Focus

1. A team of exactly 5 respondents, manager: no factor and no factor-based advice (Task 4, 6).
2. A negated or positive mention («навантаження зменшилося», «з колегами комфортно») must not become a problem (Task 2).
3. A v1 file imported while v2 is active, and more rows added to an existing v1 survey (Task 1).
4. An initiative whose team had too few respondents before or after: a message, not a number or a crash (Task 7).
5. Markup or an employee code typed into initiative fields: escaped in HTML and PDF; `E-…` refused (Task 7–9).

---

### Task 1: Methodology v2, versioned import, DEMO data

**Files:** Create `config/methodology/v2.yaml`. Modify `settings.py`, `services/import_service.py`, `demo/synthetic.py`. Test `test_methodology.py`, `test_import.py`, `test_synthetic.py`.

**Produces:** `Settings.methodology_file(version: str) -> Path`; `ImportPreview.methodology: Methodology | None`; `OPEN_8` in v2; default `methodology_version = "v2"`.

- [ ] Tests: `test_v2_keeps_every_index_hash` (`v1.item_set_hash(c) == v2.item_set_hash(c)` for all indices; questions of v2 minus v1 == `{"OPEN_8"}`); `test_v1_file_is_imported_by_v1_rules` (survey's version is `v1`, a second file with other employees for the same survey commits); `test_unknown_version_is_blocked` (`v99`, and a path-like `../v1`, give `methodology_mismatch`); `test_file_without_open_8_column_is_accepted`; `test_open_8_does_not_change_other_demo_data` (v1 and v2 generators, seed 42: rows equal without `OPEN_8`).
- [ ] Run, expect failures.
- [ ] Create v2.yaml (copy of v1, `version: v2`, title, `OPEN_8` after `OPEN_7`, assumption A13 about the question). `preview` picks the methodology from «Інфо» `methodology_version`: only `v\d+` with an existing file; blank → active. `_check_database` and `_insert` use `preview.methodology` and its own YAML file.
- [ ] DEMO: `OPEN_8` from `np.random.default_rng([seed, 8])`, ~60 % of respondents, positive / mixed / negative text by burnout and engagement latents, 6 deliberately contradicting; counter `anomaly_text_scale_mismatch` on «Інфо».
- [ ] Update tests that pin `"v1"` as active. Run the three files, expect pass.

### Task 2: Text analysis (pure)

**Files:** Create `config/nlp_factors_uk.yaml`, `services/nlp_service.py`. Test `tests/test_nlp.py`.

**Produces:**
```python
class Sentiment(StrEnum): POSITIVE, NEGATIVE, MIXED, NEUTRAL
@dataclass(frozen=True)
class FactorMatch: factor: str; confidence: float; needs_review: bool; is_primary: bool
@dataclass(frozen=True)
class TextResult: language: str; sentiment: Sentiment | None; factors: tuple[FactorMatch, ...]; key_phrases: tuple[str, ...]; needs_review: bool
class TextAnalyzer:
    version: str                      # "dict-uk-1" from the YAML
    def analyze(self, text: str, question_code: str) -> TextResult | None   # None: no content
def get_analyzer() -> TextAnalyzer    # cached
def summary(result, labels: Mapping[str, str]) -> str
```

- [ ] Tests with the weights of §4.2: phrase 0.8; topic + negative 0.7; topic in a cause question 0.7; topic alone 0.5 and review; topic + positive → no factor, except `OPEN_5`; two matches of 0.8 and 0.7 → 0.94; cap 0.95. Sentences: «Навантаження зменшилося, стало краще.» → no factor; «З колегами комфортно.» → none; «Мені не комфортно в команді.» → `team`; two factors in one answer with one primary; «немає», «-», «Нічого» → `None`; Russian text → no factors, review; every key phrase is a substring of the source; apostrophes `'`, `’`, `ʼ` are equal; a 20 000-character text finishes under 5 s.
- [ ] Test config: every factor code exists in v2; unknown code or weight outside (0, 1) → `ValueError` listing the problems.
- [ ] Implement. A token is the set of normal forms of all parses plus the word itself; a dictionary entry is a sequence of such sets that must occur in order with at most 2 other words between. A cue preceded by «не» within 2 words flips polarity.
- [ ] Run `tests/test_nlp.py`, expect pass.

### Task 3: Storage, import, backfill

**Files:** Create `db/migrations/versions/0003_stage_7.py`. Modify `db/models.py`, `services/nlp_service.py`, `services/import_service.py`, `ui/server.py`. Test `test_nlp.py`, `test_db.py`.

**Produces:** models `TextAnalysis(response_id, algorithm_version, language, sentiment, key_phrases, needs_review)` with UNIQUE(response_id, algorithm_version); `TextClassification.is_primary`; `InitiativeMetric(initiative_id, metric_name)`; `HRInitiative` gains `planned_end_date`, `result_comment`, `is_demo`, `recommendation_id`, `created_by`, `baseline_survey_id`, `follow_up_survey_id`, loses `related_metric`, `baseline_value`, `follow_up_value` (`end_date` is the actual end). `store_text_analyses(session, submission_ids) -> int`; `analyze_missing(session_factory) -> int`.

- [ ] Tests: import stores analyses in the same transaction (a failing analyser rolls the import back); replacing a submission removes its analyses; `analyze_missing` fills old texts once and returns 0 the second time, and leaves texts analysed by an older version alone; upgrade/downgrade on a database with data; `test_migration_matches_models`.
- [ ] Implement; `create_app` calls `analyze_missing` after `init_database`. Run, expect pass.

### Task 4: Texts in group factors, protection for managers

**Files:** Modify `risk_service.py`, `aggregation.py`, `analytics_service.py`, `presentation.py`, `ui/components.py`, `ui/charts.py`, `reports/charts.py`, `reports/content.py`. Test `test_analytics.py`, `test_ui.py`, `test_reports.py`.

**Produces:** `FactorSource.TEXT`; `Respondent.text_factors: frozenset[str]` (confident factors of `OPEN_8`, `B7_Q5_COMMENT`); `submission_factors(..., text_factors=())`; `FactorStat.count: int | None`, `.share: float | None`, `.floor: float` (largest tier bound ≤ share, else 0), `.text_only: int`, property `.majority` (`share is None`); `GroupReport.factors_hidden: bool`, `.factors_compared_without_texts: bool`; `presentation.factor_share(stat) -> str`, `factor_people(stat) -> str` («більшість» when hidden).

- [ ] Tests: one person with three sources counts once; unsure factors and `OPEN_1…OPEN_7` do not count; manager's report is identical with and without texts; n = 5, manager → `factors == ()`, `factors_hidden`; 8 of 10 → majority, no count, share or change, `floor == 75`; 5 of 10 → exact; a hidden share in the previous period gives no change; HR sees exact numbers; `anonymous=True` equals the manager's result; v1 → v2 factor change is present and equals the change without texts; hidden shares are absent from chart data.
- [ ] Implement. Majority rule (strict only): `base − count < min_size`. Hidden stats sort by floor, then catalogue order. `_factor_rules` covers scored and choice questions only; text comparability = same present-tense text questions and same algorithm versions.
- [ ] Run the three files, expect pass.

### Task 5: Employee conclusion

**Files:** Create `services/conclusion_service.py`. Modify `analytics_service.py`. Test `tests/test_conclusion.py`.

**Produces:**
```python
class State(StrEnum): GOOD, MIXED, POOR, UNKNOWN
class TextAgreement(StrEnum): NONE, CONFIRMS, CONTRADICTS, ONLY_TEXT
@dataclass(frozen=True)
class RelatedFactor: code: str; sources: tuple[FactorSource, ...]; past: bool
@dataclass(frozen=True)
class Conclusion: state: State; agreement: TextAgreement; needs_review: bool; burnout_related: tuple[RelatedFactor, ...]; intent_related: tuple[RelatedFactor, ...]
def conclude(m: Methodology, indices, factors: FactorMap, choices, texts: Mapping[str, TextResult]) -> Conclusion
```
`EmployeePeriod.conclusion`; `AnswerInfo.analysis: TextResult | None` (only with `include_text`).

- [ ] Tests: all 6 cells of §6.1 and all 5 rows of §6.2; intent 0 vs 100 gives the same state; burnout-related factors are empty at low burnout; `OPEN_4` factors have `past=True`; indices are equal with and without texts.
- [ ] Implement; run, expect pass.

### Task 6: Recommendations

**Files:** Create `config/recommendations.yaml`, `services/recommendation_service.py`. Test `tests/test_recommendations.py`.

**Produces:**
```python
class Priority(StrEnum): HIGH, MEDIUM, LOW
@dataclass(frozen=True)
class Advice: theme: str; title: str; factor: str | None; problem: str; data_basis: str; action: str; expected_result: str; responsible_role: str; timeframe: str; verification: str; priority: Priority; score: float; metrics: tuple[str, ...]; note: str
class RecommendationLibrary: version: str; share_bounds: tuple[float, ...]
    def for_group(self, report: GroupReport) -> tuple[Advice, ...]
    def for_employee(self, period: EmployeePeriod) -> tuple[Advice, ...]
def get_library() -> RecommendationLibrary
class RecommendationService(analytics): group(principal, survey_id, team_id=None, *, compare_to=None, filters=NO_FILTERS, anonymous=False) -> tuple[Advice, ...] | SuppressedResult; employee(principal, pseudonymous_id, survey_id) -> tuple[Advice, ...]
```

- [ ] Tests: shares 29.9 / 30 / 49.9 / 50 / 74.9 / 75 → none, 1, 1, 2, 2, 3; workload + lack_resources and no_development + no_career give one advice each; `other` gives none; the §7.2 example scores 0.30, medium; high-intent share gives advice, for a manager only with a visible distribution; hidden share → «більшості респондентів» and no digits of the share; n = 5 manager → no factor advice; top 5 / top 3; every theme has 4 actions and every TZ §11.4 field non-empty; level 3 of workload contains «розглянути»; manager without the team → `PermissionDenied`, audited; `employee` needs `VIEW_INDIVIDUAL`.
- [ ] Implement with the texts of §7.3 verbatim. `VIEW_RECOMMENDATIONS` is checked in `RecommendationService`. Run, expect pass.

### Task 7: Initiatives

**Files:** Create `services/initiative_service.py`. Modify `security/audit.py` (`AuditAction.INITIATIVE`). Test `tests/test_initiatives.py`.

**Produces:**
```python
@dataclass(frozen=True)
class InitiativeData: title; description; team_id: int | None; owner_user_id: int | None; start_date; planned_end_date; end_date; status: InitiativeStatus; metrics: tuple[str, ...]; result_comment; baseline_survey_id: int | None; follow_up_survey_id: int | None
@dataclass(frozen=True)
class MetricOutcome: code: str; title: str; change: Change | None; message: str
@dataclass(frozen=True)
class InitiativeView: id: int; data: InitiativeData; team: str | None; owner: str | None; created_at; is_demo: bool; baseline: SurveyInfo | None; follow_up: SurveyInfo | None; outcomes: tuple[MetricOutcome, ...]; message: str
class InitiativeService(analytics): list(principal, *, is_demo, team_id=None, until: date | None = None); get(principal, id); create(principal, data, *, is_demo, advice: Advice | None = None, survey_id=None) -> int; update(principal, id, data); owners(principal) -> list[Option]
```

- [ ] Tests: baseline = latest survey of the team on or before the start; follow-up = first after `end_date`; chosen surveys override; no follow-up → «Ще немає опитування після завершення»; suppressed group → its message, no values; incomparable methodology → reason; `until` hides later surveys; manager sees own teams only, never organisation-wide ones, cannot create or update; completed without `end_date`, end before start, empty title, no or unknown metric, DEMO/REAL mismatch of chosen surveys → `InvalidRequestError`; `E-` + 20 hex in any text is refused; advice is stored and linked, and `InitiativeView` has no field of it; audit has ids and status but no texts.
- [ ] Implement; values come from `team_report` / `organization_report` with `compare_to`. Run, expect pass.

### Task 8: UI

**Files:** Create `ui/recommendations_tab.py`, `ui/initiatives_tab.py`. Modify `ui/context.py`, `ui/layout.py`, `ui/employee_tab.py`, `ui/components.py`. Test `test_ui.py`.

- [ ] Tests: tab lists per role (both tabs for HR and manager, none for admin); every page fills all outputs; a manager's output of both tabs has no pseudonym, key phrase or HR form; forged create by a manager is denied; «Створити ініціативу» makes an initiative with the advice linked and without numbers in the description; `<b>` in a title is escaped; the profile shows the conclusion, advice and «Потребує перевірки», and texts' analysis only with `VIEW_TEXT_RESPONSES`.
- [ ] Implement in the order of TZ §13.2 (after «Динаміка»); cards as in §9; handlers through `ctx.handler`, `api_name=False`. Run, expect pass.

### Task 9: PDF

**Files:** Modify `reports/content.py`, `services/reporting_service.py`. Test `test_reports.py`.

- [ ] Tests: advice in all three reports with the library version; initiatives in the team report with the causality note, only those started by the survey date and without later surveys; conclusion in the employee report without key phrases; HR's anonymous version equals the manager's; a pseudonym in an initiative stops an anonymous report; markup is printed, not interpreted.
- [ ] Implement; run, expect pass.

### Task 10: Verification and hand-over

- [ ] Full `pytest` with coverage (`COVERAGE_CORE=sysmon`) and `ruff check .`: all green.
- [ ] On a separate `PA_DATA_DIR`: seed, start the app, check in Chrome as `hr_demo` and `manager_demo`: import, profile, both new tabs, initiative from advice, the reports tab.
- [ ] Copy of the existing `data/database` upgrades to 0003 and opens.
- [ ] Review the whole diff against the spec; fix what is found.
- [ ] Update `HANDOFF.md` (state, structure, decisions, log, stage 8 criteria), `docs/PLAN.md` §3/§6/§7 and `README.md` where they differ from the result. One commit with the spec and the plan.
