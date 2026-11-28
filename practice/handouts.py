import json
import sqlite3
from dataclasses import dataclass, replace

from intake.edition import Delivery
from lesson.contract import (
    BusinessError, canonical_json, fields, identifier, stable_id, write_transaction,
)
from lesson.register import SIDES, LessonRecord, LessonRegistry
from freeze.selection import parse_selection, Selection
from practice.ranges import PracticeRange, PracticeRangeStore
from practice.receipts import PracticeReceiptLedger
from reading.legends import build_legend
from reading.origins import build_origins
from reading.plates import render_plates


@dataclass(frozen=True)
class PracticeHandout:
    issue_id: str
    lesson: str
    handout: str
    selected: dict
    ends: dict[str, str | int]
    plates: list[dict]
    legend: dict
    origins: list[dict]

    def payload(self) -> dict:
        return {
            'issue_id': self.issue_id,
            'lesson': self.lesson,
            'handout': self.handout,
            'selected': self.selected,
            'ends': self.ends,
            'plates': self.plates,
            'legend': self.legend,
            'origins': self.origins,
        }


@dataclass(frozen=True)
class PracticeRequest:
    lesson: str
    handout: str
    selected: dict
    status: str
    issue_id: str | None = None

    def payload(self) -> dict:
        return {
            'lesson': self.lesson,
            'handout': self.handout,
            'selected': self.selected,
            'status': self.status,
        }


class PracticeRequestStore:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    @staticmethod
    def initialize(connection: sqlite3.Connection) -> None:
        connection.execute('''
            CREATE TABLE IF NOT EXISTS practice_handout_requests (
                lesson TEXT NOT NULL REFERENCES lessons(lesson),
                handout TEXT NOT NULL,
                selection_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('pending', 'issued')),
                issue_id TEXT UNIQUE,
                CHECK ((status = 'pending' AND issue_id IS NULL)
                    OR (status = 'issued' AND issue_id IS NOT NULL)),
                PRIMARY KEY (lesson, handout)
            )
        ''')

    def find(self, lesson: str, handout: str) -> PracticeRequest | None:
        row = self.connection.execute('''
            SELECT selection_json, status, issue_id FROM practice_handout_requests
            WHERE lesson = ? AND handout = ?
        ''', (lesson, handout)).fetchone()
        if row is None:
            return None
        selection_json, status, issue_id = row
        return PracticeRequest(lesson, handout, json.loads(selection_json), status, issue_id)

    def record_pending(self, lesson: str, handout: str, selected: dict) -> PracticeRequest:
        self.connection.execute('''
            INSERT INTO practice_handout_requests (lesson, handout, selection_json, status)
            VALUES (?, ?, ?, 'pending')
        ''', (lesson, handout, canonical_json(selected)))
        return PracticeRequest(lesson, handout, selected, 'pending')

    def record_issued(self, request: PracticeRequest, issue_id: str) -> PracticeRequest:
        updated = self.connection.execute('''
            UPDATE practice_handout_requests SET status = 'issued', issue_id = ?
            WHERE lesson = ? AND handout = ? AND status = 'pending'
        ''', (issue_id, request.lesson, request.handout))
        if updated.rowcount != 1:
            raise RuntimeError('The handout was no longer pending within its issue transaction')
        return PracticeRequest(request.lesson, request.handout, request.selected, 'issued', issue_id)


class PracticeSnapshotStore:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    @staticmethod
    def initialize(connection: sqlite3.Connection) -> None:
        connection.execute('''
            CREATE TABLE IF NOT EXISTS practice_handout_snapshots (
                issue_id TEXT PRIMARY KEY,
                lesson TEXT NOT NULL,
                handout TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                UNIQUE (lesson, handout),
                FOREIGN KEY (lesson, handout)
                    REFERENCES practice_handout_requests (lesson, handout)
            )
        ''')

    def save(self, handout: PracticeHandout) -> None:
        self.connection.execute('''
            INSERT INTO practice_handout_snapshots (issue_id, lesson, handout, snapshot_json)
            VALUES (?, ?, ?, ?)
        ''', (handout.issue_id, handout.lesson, handout.handout, canonical_json(handout.payload())))

    def find(self, issue_id: str) -> PracticeHandout | None:
        row = self.connection.execute(
            'SELECT snapshot_json FROM practice_handout_snapshots WHERE issue_id = ?', (issue_id,),
        ).fetchone()
        if row is None:
            return None
        return PracticeHandout(**json.loads(row[0]))


def read_request(request: PracticeRequest, snapshots: PracticeSnapshotStore) -> dict:
    if request.issue_id is None:
        return request.payload()
    snapshot = snapshots.find(request.issue_id)
    if snapshot is None or (snapshot.lesson, snapshot.handout) != (request.lesson, request.handout):
        raise RuntimeError('An issued practice handout must have its own fixed snapshot')
    return {**request.payload(), **snapshot.payload()}


def _parse_selected(value, lesson: LessonRecord) -> Selection:
    return parse_selection(value, lesson)


def _collect(
    lesson: LessonRecord, mark_range: PracticeRange, ledger: PracticeReceiptLedger,
) -> tuple[tuple[Delivery, ...], tuple[Delivery, ...]] | None:
    public = mark_range.public_identities(lesson)
    records = []
    for side, desk in enumerate(lesson.desks):
        entries = mark_range.marks[SIDES[side]]
        received = []
        for original, sequence in entries:
            receipt = ledger.by_parts(lesson.lesson, desk, original)
            if receipt is None:
                return None
            delivery = receipt.delivery
            if delivery.sequence != sequence:
                raise BusinessError(409, 'sequence_conflict', 'A received original occupies a different desk sequence')
            if delivery.reference is not None and delivery.reference.key() not in public:
                delivery = replace(delivery, reference=None)
            received.append(delivery)
        records.append(tuple(received))
    return tuple(records)


def _build(lesson: LessonRecord, handout: str, selected: dict, records) -> PracticeHandout:
    ends = {
        side: entries[-1].identity.original if entries else 0
        for side, entries in zip(SIDES, records, strict=True)
    }
    return PracticeHandout(
        stable_id('practice-issue', [lesson.lesson, handout, selected]),
        lesson.lesson, handout, selected, ends,
        render_plates(lesson, records), build_legend(lesson, ends), build_origins(records),
    )


def finalize_practice_handout(connection: sqlite3.Connection, payload: dict) -> dict:
    body = fields(payload, ('lesson', 'handout', 'selected'))
    lesson_id = identifier(body['lesson'], 'lesson')
    handout = identifier(body['handout'], 'handout')

    with write_transaction(connection):
        lesson = LessonRegistry(connection).require(lesson_id)
        selected = _parse_selected(body['selected'], lesson).payload()
        requests = PracticeRequestStore(connection)
        snapshots = PracticeSnapshotStore(connection)
        request = requests.find(lesson_id, handout)
        if request is None:
            request = requests.record_pending(lesson_id, handout, selected)
        else:
            if request.selected != selected:
                raise BusinessError(409, 'selection_conflict', 'This handout number has different original selections')
            if request.status == 'issued':
                return read_request(request, snapshots)

        mark_range = PracticeRangeStore(connection).find(lesson_id, request.selected)
        if mark_range is None:
            return request.payload()
        records = _collect(lesson, mark_range, PracticeReceiptLedger(connection, lesson))
        if records is None:
            return request.payload()
        handout_value = _build(lesson, handout, request.selected, records)
        snapshots.save(handout_value)
        issued = requests.record_issued(request, handout_value.issue_id)
        return {**issued.payload(), **handout_value.payload()}


def read_practice_handout(connection: sqlite3.Connection, query: dict) -> dict:
    body = fields(query, ('lesson', 'handout'))
    lesson = identifier(body['lesson'], 'lesson')
    handout = identifier(body['handout'], 'handout')
    request = PracticeRequestStore(connection).find(lesson, handout)
    if request is None:
        raise BusinessError(404, 'handout_not_found', 'No practice handout has that number in this lesson')
    return read_request(request, PracticeSnapshotStore(connection))
