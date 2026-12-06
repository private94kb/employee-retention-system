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
