"""Settings (TZ §13.2 item 14) for the administrator: users, backups, journal, parameters.

The journal filters have their own handler. As page inputs they would render the whole page again
and wipe a half-filled user form.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import gradio as gr

from people_analytics.db.base import Role
from people_analytics.presentation import AUDIT_ACTION_LABELS, ROLE_LABELS, local_time
from people_analytics.security.access_control import Permission, Principal
from people_analytics.services.admin_service import Journal, Parameter, UserData, UserView
from people_analytics.services.analytics_service import InvalidRequestError
from people_analytics.services.backup_service import NO_KEY, BackupState
from people_analytics.ui import components as c
from people_analytics.ui.base import Page, select
from people_analytics.ui.context import ANY, Query

NEW = 0  # value of the selector; real ids start from 1
NEEDED = (Permission.MANAGE_USERS, Permission.MANAGE_BACKUPS, Permission.VIEW_AUDIT_LOG,
          Permission.MANAGE_SETTINGS)
USERS_HINT = ("HR бачить індивідуальні дані всіх працівників, менеджер — лише знеособлені "
              "результати призначених команд. Надавайте роль HR тільки тим, кому вона потрібна. "
              "Усі зміни записуються в журнал.")
BACKUP_HINT = ("Копія містить обидві бази даних і файли моделей, зашифровані ключем "
               "PA_BACKUP_KEY. Переносьте копії на інший носій, а файл .env із ключем і секретом "
               "псевдонімізації зберігайте окремо від них. Відновлення виконується командою при "
               "зупиненому застосунку: uv run python -m people_analytics.backup restore ФАЙЛ")
JOURNAL_HINT = "Коди працівників у журналі приховано. Відповідей і паролів у ньому немає."
PARAMETERS_HINT = ("Тут параметри лише показано. Вони змінюються у файлах і діють після "
                   "перезапуску. Зміна порогів методики потребує її нової версії, щоб старі "
                   "результати не змінилися непомітно.")


class SettingsPage(Page):
    key, title = "settings", "Налаштування"

    def allowed(self, principal: Principal) -> bool:
        return all(map(principal.has, NEEDED))

    def build(self) -> None:
        with gr.Tabs():
            with gr.Tab("Користувачі"):
                users = gr.HTML()
                self.selected = gr.Dropdown([], label="Користувач", interactive=True)
                with gr.Row():
                    username = gr.Textbox(label="Логін", max_lines=1)
                    self.role = gr.Dropdown([(v, k.value) for k, v in ROLE_LABELS.items()],
                                            label="Роль", interactive=True)
                    password = gr.Textbox(label="Пароль", type="password", max_lines=1)
                self.teams = gr.Dropdown([], multiselect=True, label="Команди менеджера",
                                         interactive=True)
                active = gr.Checkbox(label="Обліковий запис увімкнено", interactive=True)
                self.save_button = gr.Button("Зберегти", variant="primary")
            with gr.Tab("Резервні копії"):
                self.backups = gr.HTML()
                self.backup_button = gr.Button("Створити копію", variant="primary")
            with gr.Tab("Журнал дій") as self.journal_tab:
                with gr.Row():
                    action = gr.Dropdown([("Усі", ANY),
                                          *((v, k.value) for k, v in AUDIT_ACTION_LABELS.items())],
                                         value=ANY, label="Дія", interactive=True)
                    journal_user = gr.Dropdown([], label="Користувач", interactive=True)
                    failed = gr.Checkbox(label="Лише невдалі та відхилені", interactive=True)
                    number = gr.Number(value=1, precision=0, minimum=1, label="Сторінка",
                                       interactive=True)
                self.journal = gr.HTML()
            with gr.Tab("Параметри"):
                parameters = gr.HTML()
        self.inputs = [self.selected]
        self.fields = [username, self.role, password, self.teams, active]
        self.journal_inputs = [action, journal_user, failed, number]
        self.outputs = [users, self.selected, *self.fields, self.backups, self.backup_button,
                        *self.journal_inputs, self.journal, parameters]

    def render_or_empty(self, principal: Principal, query: Query | None, *inputs: Any
                        ) -> list[Any]:
        """The period at the top does not matter here."""
        return self.render(principal, query, *inputs)

    def render(self, principal: Principal, query: Query | None, *inputs: Any) -> list[Any]:
        admin = self.ctx.admin
        rows = admin.list_users(principal)
        choice = select([("Новий користувач", NEW), *((u.data.username, u.id) for u in rows)],
                        inputs[0])
        view = next((u for u in rows if u.id == choice["value"]), None)
        data = view.data if view else UserData("", Role.MANAGER)
        return [
            c.page(c.banner(USERS_HINT), users_table(rows)), choice,
            gr.update(value=data.username, interactive=view is None),
            gr.update(value=data.role.value),
            gr.update(value="", label="Новий пароль (порожньо — не змінювати)" if view
                      else "Пароль"),
            gr.update(choices=[(t.name, t.id) for t in admin.teams(principal)],
                      value=list(data.team_ids), visible=data.role is Role.MANAGER),
            gr.update(value=data.active),
            *self.backup_state(principal),
            gr.update(value=ANY),
            gr.update(choices=[("Усі", ANY), *((u.data.username,) * 2 for u in rows)], value=ANY),
            gr.update(value=False), gr.update(value=1),
            self.show_journal(principal, ANY, ANY, False, 1),
            parameters_html(admin.parameters(principal))]

    # -- actions ---------------------------------------------------------------------

    def save(self, principal: Principal, selected: int | None, username: str | None,
             role: str | None, password: str | None, teams: Sequence[int] | None,
             active: bool | None) -> Any:
        """New value of the selector; the page is rendered afterwards."""
        if role not in list(Role):
            raise InvalidRequestError("Оберіть роль.")
        # The field with teams is hidden for the other roles but keeps its value.
        chosen = tuple(teams or ()) if role == Role.MANAGER else ()
        data = UserData((username or "").strip(), Role(role), chosen, bool(active))
        if selected:
            self.ctx.admin.update_user(principal, selected, data, password)
        else:
            selected = self.ctx.admin.create_user(principal, data, password or "")
        gr.Info(f"Дані користувача {c.esc(data.username)} збережено.", title="Готово")
        return select([("Новий користувач", NEW), *(
            (u.data.username, u.id) for u in self.ctx.admin.list_users(principal))], selected)

    def backup_state(self, principal: Principal) -> list[Any]:
        state = self.ctx.backups.state(principal)
        return [backups_html(state), gr.update(interactive=state.key_ready)]

    def create_backup(self, principal: Principal) -> list[Any]:
        self.ctx.backups.create(principal)
        gr.Info("Копію створено й перевірено.", title="Готово")
        return self.backup_state(principal)

    def show_journal(self, principal: Principal, action: str | None, username: str | None,
                     failed: bool | None, number: float | None) -> str:
        return journal_html(self.ctx.admin.journal(
            principal, action=action or None, username=username or None,
            failed_only=bool(failed), page=int(number or 1)))


# --------------------------------------------------------------------------- sections


def users_table(rows: Sequence[UserView]) -> str:
    return c.table(("Логін", "Роль", "Команди", "Стан", "Останній вхід"), [
        [c.esc(u.data.username), ROLE_LABELS[u.data.role], teams_text(u),
         "увімкнено" if u.data.active else "вимкнено",
         local_time(u.last_login_at) if u.last_login_at else "ще не було"] for u in rows])


def teams_text(user: UserView) -> str:
    if user.data.role is Role.MANAGER:
        return c.esc(", ".join(user.teams)) if user.teams else "не призначено"
    return "усі" if user.data.role is Role.HR else c.DASH


def backups_html(state: BackupState) -> str:
    return c.page(
        c.banner(BACKUP_HINT), "" if state.key_ready else c.banner(NO_KEY, "warning"),
        c.banner("У теці копій є незашифровані дані: " + ", ".join(state.unencrypted)
                 + ". Видаліть їх, якщо вони більше не потрібні.", "warning")
        if state.unencrypted else "",
        c.table(("Створено", "Розмір, КБ", "Файл у data/backups"), [
            [f"{b.created_at:%d.%m.%Y %H:%M}", c.number(b.size / 1e3), c.esc(b.name)]
            for b in state.backups], numeric=(1,)) if state.backups else c.muted("Копій ще немає."))


def journal_html(journal: Journal) -> str:
    rows = [[local_time(e.occurred_at), c.esc(e.username),
             c.esc(AUDIT_ACTION_LABELS.get(e.action, e.action)),
             "так" if e.success else c.status("red", "!", "ні"), c.esc(e.target),
             c.esc(e.details)] for e in journal.entries]
    return c.page(
        c.muted(f"{JOURNAL_HINT} Записів: {journal.total}. Сторінка {journal.page} з "
                f"{journal.pages}, спершу найновіші."),
        c.table(("Час", "Користувач", "Дія", "Успішно", "Об'єкт", "Подробиці"), rows)
        if rows else c.muted("Таких записів немає."))


def parameters_html(parameters: Sequence[Parameter]) -> str:
    return c.page(c.banner(PARAMETERS_HINT), c.table(
        ("Параметр", "Значення", "Де змінюється"),
        [[c.esc(p.title), c.esc(p.value), c.esc(p.source)] for p in parameters]))
