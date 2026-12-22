from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.models.workspace import (
    Action,
    AppStateRevision,
    Goal,
    Reflection,
    utc_now,
)
from app.schemas.workspace import (
    WORKSPACE_VERSION,
    WorkspaceActionResponse,
    WorkspaceGoalResponse,
    WorkspacePutRequest,
    WorkspaceReflectionResponse,
    WorkspaceSnapshotResponse,
)

SYNC_CONFLICT_MESSAGE = "云端数据已有更新，请先重新加载。"
VALIDATION_MESSAGE = "请求参数校验失败"
DAILY_FOCUS_MESSAGE = "同一天最多只能有一件今日关键进展"


@dataclass(frozen=True)
class _NormalizedAction:
    id: str
    title: str
    date: date
    goal_id: str | None
    completed: bool
    completed_at: datetime | None
    is_daily_focus: bool
    from_goal_next_action: bool
    created_at: datetime


def get_workspace(db: Session, user_id: str) -> WorkspaceSnapshotResponse:
    revision_row = db.get(AppStateRevision, user_id)
    goals = db.scalars(
        select(Goal)
        .where(Goal.user_id == user_id)
        .order_by(Goal.created_at.asc(), Goal.id.asc())
    ).all()
    actions = db.scalars(
        select(Action)
        .where(Action.user_id == user_id)
        .order_by(Action.date.asc(), Action.created_at.asc(), Action.id.asc())
    ).all()
    reflections = db.scalars(
        select(Reflection)
        .where(Reflection.user_id == user_id)
        .order_by(Reflection.date.asc())
    ).all()

    return WorkspaceSnapshotResponse(
        version=WORKSPACE_VERSION,
        revision=revision_row.revision if revision_row is not None else 0,
        updated_at=revision_row.updated_at if revision_row is not None else None,
        goals=[WorkspaceGoalResponse.model_validate(goal) for goal in goals],
        actions=[WorkspaceActionResponse.model_validate(action) for action in actions],
        reflections=[
            WorkspaceReflectionResponse.model_validate(reflection)
            for reflection in reflections
        ],
    )


def _validate_goals(payload: WorkspacePutRequest) -> None:
    seen_ids: set[str] = set()
    for goal in payload.goals:
        if goal.id in seen_ids:
            raise APIError(
                400,
                "VALIDATION_ERROR",
                VALIDATION_MESSAGE,
                {"goals": "目标 ID 不能重复"},
            )
        seen_ids.add(goal.id)


def _normalize_actions(
    payload: WorkspacePutRequest,
    goal_ids: set[str],
) -> list[_NormalizedAction]:
    seen_ids: set[str] = set()
    focus_dates: set[date] = set()
    normalized: list[_NormalizedAction] = []
    for action in payload.actions:
        if action.id in seen_ids:
            raise APIError(
                400,
                "VALIDATION_ERROR",
                VALIDATION_MESSAGE,
                {"actions": "行动 ID 不能重复"},
            )
        seen_ids.add(action.id)

        goal_id = action.goal_id if action.goal_id in goal_ids else None
        is_daily_focus = bool(action.is_daily_focus and goal_id is not None)
        if is_daily_focus:
            if action.date in focus_dates:
                raise APIError(
                    400,
                    "VALIDATION_ERROR",
                    DAILY_FOCUS_MESSAGE,
                    {"actions": DAILY_FOCUS_MESSAGE},
                )
            focus_dates.add(action.date)

        normalized.append(
            _NormalizedAction(
                id=action.id,
                title=action.title,
                date=action.date,
                goal_id=goal_id,
                completed=action.completed,
                completed_at=action.completed_at if action.completed else None,
                is_daily_focus=is_daily_focus,
                from_goal_next_action=action.from_goal_next_action,
                created_at=action.created_at,
            )
        )
    return normalized


def _validate_reflections(payload: WorkspacePutRequest) -> None:
    seen_dates: set[date] = set()
    for reflection in payload.reflections:
        if reflection.date in seen_dates:
            raise APIError(
                400,
                "VALIDATION_ERROR",
                VALIDATION_MESSAGE,
                {"reflections": "同一天只能保存一份复盘"},
            )
        seen_dates.add(reflection.date)


def _conflict() -> APIError:
    return APIError(409, "SYNC_CONFLICT", SYNC_CONFLICT_MESSAGE)


def replace_workspace(
    db: Session,
    user_id: str,
    payload: WorkspacePutRequest,
) -> WorkspaceSnapshotResponse:
    # Persist at millisecond precision, matching ISO 8601 `...sssZ` output.
    now = utc_now()
    now = now.replace(microsecond=(now.microsecond // 1000) * 1000)

    # The authentication dependency has already opened the session transaction.
    # Lock the revision row so that the compare -> replace sequence is serialized
    # for one user. SQLite ignores FOR UPDATE, which is fine for unit tests.
    revision_row = db.scalar(
        select(AppStateRevision)
        .where(AppStateRevision.user_id == user_id)
        .with_for_update()
    )
    current_revision = revision_row.revision if revision_row is not None else 0
    if payload.base_revision != current_revision:
        raise _conflict()

    _validate_goals(payload)
    goal_ids = {goal.id for goal in payload.goals}
    normalized_actions = _normalize_actions(payload, goal_ids)
    _validate_reflections(payload)

    goal_rows = [
        Goal(
            user_id=user_id,
            id=goal.id,
            title=goal.title,
            why=goal.why,
            target_date=goal.target_date,
            progress=goal.progress,
            next_action=goal.next_action,
            created_at=goal.created_at,
            updated_at=now,
        )
        for goal in payload.goals
    ]
    action_rows = [
        Action(
            user_id=user_id,
            id=action.id,
            title=action.title,
            date=action.date,
            goal_id=action.goal_id,
            completed=action.completed,
            completed_at=action.completed_at,
            is_daily_focus=action.is_daily_focus,
            daily_focus_date=action.date if action.is_daily_focus else None,
            from_goal_next_action=action.from_goal_next_action,
            created_at=action.created_at,
            updated_at=now,
        )
        for action in normalized_actions
    ]
    reflection_rows = [
        Reflection(
            user_id=user_id,
            date=reflection.date,
            win=reflection.win,
            lesson=reflection.lesson,
            next_step=reflection.next_step,
            updated_at=now,
        )
        for reflection in payload.reflections
    ]

    next_revision = current_revision + 1
    try:
        if revision_row is None:
            revision_row = AppStateRevision(
                user_id=user_id,
                revision=next_revision,
                updated_at=now,
            )
            db.add(revision_row)
        else:
            revision_row.revision = next_revision
            revision_row.updated_at = now

        # Full replacement inside the same transaction as the revision update.
        db.execute(delete(Action).where(Action.user_id == user_id))
        db.execute(delete(Goal).where(Goal.user_id == user_id))
        db.execute(delete(Reflection).where(Reflection.user_id == user_id))
        db.add_all(goal_rows)
        db.add_all(action_rows)
        db.add_all(reflection_rows)
        db.commit()
    except IntegrityError:
        # A concurrent first save can win the revision primary key race after
        # both requests observed revision 0. Roll back everything and ask the
        # losing client to reload instead of surfacing a partial snapshot.
        db.rollback()
        raise _conflict() from None
    except Exception:
        db.rollback()
        raise

    # Build the response from a fresh read so it reflects exactly what the
    # database persisted (for example MySQL DATETIME rounding), matching GET.
    db.expire_all()
    return get_workspace(db, user_id)
