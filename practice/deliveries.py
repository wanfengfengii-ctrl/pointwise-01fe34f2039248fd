import sqlite3

from drawing.history import MarkHistory
from intake.edition import Delivery
from lesson.contract import BusinessError, OriginalIdentity
from lesson.register import LessonRegistry


def export_practice_delivery(connection: sqlite3.Connection, query: dict) -> dict:
    identity = OriginalIdentity.from_wire(query)
    lesson = LessonRegistry(connection).require(identity.lesson)
    if identity.desk not in lesson.desks:
        raise BusinessError(400, 'invalid_request', 'The desk is outside this lesson')
    history = MarkHistory(connection, lesson.layout)
    mark = history.find(identity)
    if mark is None or mark.audience != 'public':
        raise BusinessError(404, 'mark_not_found', 'No public mark has that original number at this desk')

    reference = mark.reference
    if reference is not None:
        target = history.find(reference)
        if target is None or target.audience != 'public':
            reference = None
    delivery = Delivery(mark.identity, mark.sequence, mark.stroke, reference)
    return delivery.payload()
