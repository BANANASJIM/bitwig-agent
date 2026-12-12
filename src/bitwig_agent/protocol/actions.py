from __future__ import annotations

from typing import Literal

from pydantic import Field

from bitwig_agent.protocol.annotations import OPEN_WORLD_EDIT, STEER
from bitwig_agent.protocol.base import Nonempty, StatusArgs, StrictModel, ToolSpec, omitted


class ActionArgs(StatusArgs):
    actionId: Nonempty
    discardUnsavedChanges: bool = omitted(
        description="Only with explicit user consent: allow Quit/Close/New/Open when the project is not observed saved."
    )


class ActionListArgs(StatusArgs):
    query: str = omitted(min_length=1, max_length=4096, description="Case-insensitive substring of actionId or name.")
    category: str = omitted(min_length=1, max_length=4096, description="Exact category id or name, case-insensitive.")
    limit: int = Field(default=100, ge=1, le=1000)
    offset: int = Field(default=0, ge=0, le=100000, description="Matching actions to skip: a previous nextOffset.")


DIALOG_BUTTONS = ("yes", "no", "ok", "cancel")


class DialogExpect(StrictModel):
    title: Nonempty = Field(description="The title status.dialog showed: another dialog is refused (target_changed).")


class DialogAnswerArgs(StatusArgs):
    button: Literal[DIALOG_BUTTONS] = Field(description="The button to press, one of status.dialog.buttons.")  # type: ignore[valid-type]
    expect: DialogExpect = omitted()


DIALOG_ANSWER_DESCRIPTION = (
    "Answer the modal dialog Bitwig shows (status.dialog {title, message, buttons}; while one is open status says "
    "projectReady=false, projectReadyReason modal_dialog, and project writes are refused dialog_open, the message "
    "naming the dialog). Presses button through Bitwig's own dialog actions; pass expect {title} to answer only the dialog "
    "you read. What a button does is the dialog's, so ask the user unless the answer is part of their request. "
    "Refused (nothing pressed): no dialog open (target_not_found), a button the dialog does not show "
    "(invalid_params), another title (target_changed). outcome applied once that dialog is observed closed "
    "(verification native_readback); dialog then names one that opened next. Not observed closed: outcome unknown, "
    "held until ack after you inspect status (reason not_observed, with the dialog hold); never answer again blindly. The result also carries answered (the dialog pressed)."
)
ACTIONS_LIST_DESCRIPTION = "List native host Action IDs, names and categories (catalog is several hundred rows: filter with query/category). A page holds limit rows (default 100) from offset; total counts every match, complete is true only when one page from offset 0 held them all, rows are {actionId, name, category {id, name} | null} from Application.getActions() (the host's current IDs and localized names, not guessed command names), and nextOffset, present while more follow, is the offset of the next page. Availability does not prove completion in the current UI context."
ACTIONS_INVOKE_DESCRIPTION = "Invoke one exact ID from actions.list in the current host/UI context. May edit the project or open a dialog. Quit closes every open tab and only the current tab is observable, so it always needs discardUnsavedChanges=true; Close needs the current tab observed saved (projectModified=false) or discardUnsavedChanges=true. Consent comes from the user only. New/Open open another tab and are not guarded. An absent ID is unknown_name; Quit without consent is unsaved_changes. Returns {outcome sent, actionId} only, never completion (a dispatched save/export Action is not proof of a written file; actions may depend on selection/focus or open dialogs); no retries, polling or GUI fallback; inspect state before another write and do not blindly retry."


SPECS: dict[str, ToolSpec] = {
    "actions.list": ToolSpec(
        ActionListArgs, ACTIONS_LIST_DESCRIPTION, True, examples=({"query": "scene", "limit": 20},), records="actions"
    ),
    "actions.invoke": ToolSpec(
        ActionArgs,
        ACTIONS_INVOKE_DESCRIPTION,
        False,
        examples=({"actionId": "from-actions.list"},),
        annotations=OPEN_WORLD_EDIT,
    ),
    "dialog.answer": ToolSpec(
        DialogAnswerArgs,
        DIALOG_ANSWER_DESCRIPTION,
        False,
        examples=({"button": "no", "expect": {"title": "Import Tempo Automation"}},),
        annotations=STEER,
    ),
}
