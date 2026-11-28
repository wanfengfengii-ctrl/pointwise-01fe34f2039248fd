import sqlite3

from drawing.history import AUDIENCES, ConfirmedMark, MarkHistory
from drawing.references import resolve_peer_reference
from drawing.strokes import normalize_stroke
from lesson.contract import BusinessError, OriginalIdentity, fields, invalid, stable_id, write_transaction
from lesson.register import LessonRegistry


def _audience(value) -> str:
    if value is None:
        return 'public'
    if value not in AUDIENCES:
        raise invalid('audience must be public or teacher')
    return value


def confirm_mark(connection: sqlite3.Connection, payload: dict) -> dict:
    body = fields(payload, ('lesson', 'desk', 'original', 'stroke'), ('reference', 'audience'))
    identity = OriginalIdentity.from_wire({key: body[key] for key in ('lesson', 'desk', 'original')})
    audience = _audience(body.get('audience'))

    with write_transaction(connection):
        lesson = LessonRegistry(connection).require(identity.lesson)
        if identity.desk not in lesson.desks:
            raise invalid('The desk is outside this lesson')
        history = MarkHistory(connection, lesson.layout)
        stroke = normalize_stroke(body['stroke'], lesson.layout)
        reference = resolve_peer_reference(body.get('reference'), lesson, identity.desk, history)
        existing = history.find(identity)
        if existing is not None:
            if (existing.stroke, existing.reference) != (stroke, reference):
                raise BusinessError(409, 'confirmation_conflict', 'This original has a different confirmation')
            if existing.audience != audience:
                raise BusinessError(409, 'confirmation_conflict', 'This original has a different first classification')
            return existing.payload()

        mark = ConfirmedMark(
            identity, history.next_sequence(identity.lesson, identity.desk), stroke,
            reference, stable_id('confirm', identity.key()), audience,
        )
        history.append(mark)
        return mark.payload()
