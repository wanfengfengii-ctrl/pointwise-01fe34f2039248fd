import json
import sqlite3
from dataclasses import dataclass

from drawing.strokes import Stroke, normalize_stroke
from lesson.contract import OriginalIdentity, canonical_json
from lesson.layout import Layout


AUDIENCES = ('public', 'teacher')


@dataclass(frozen=True)
class ConfirmedMark:
    identity: OriginalIdentity
    sequence: int
    stroke: Stroke
    reference: OriginalIdentity | None
    confirmation_id: str
    audience: str = 'public'

    def payload(self) -> dict:
        return {
            'identity': self.identity.payload(),
            'sequence': self.sequence,
            'stroke': self.stroke.payload(),
            'reference': self.reference.payload() if self.reference is not None else None,
            'confirmation_id': self.confirmation_id,
        }


class MarkHistory:
    def __init__(self, connection: sqlite3.Connection, layout: Layout):
        self.connection = connection
        self.layout = layout

    @staticmethod
    def initialize(connection: sqlite3.Connection) -> None:
        connection.execute('''
            CREATE TABLE IF NOT EXISTS confirmed_marks (
                lesson TEXT NOT NULL REFERENCES lessons(lesson),
                desk TEXT NOT NULL,
                original TEXT NOT NULL,
                sequence INTEGER NOT NULL CHECK (sequence > 0),
                stroke_json TEXT NOT NULL,
                reference_json TEXT,
                confirmation_id TEXT NOT NULL UNIQUE,
                audience TEXT NOT NULL DEFAULT 'public' CHECK (audience IN ('public', 'teacher')),
                PRIMARY KEY (lesson, desk, original),
                UNIQUE (lesson, desk, sequence)
            )
        ''')
        columns = {row[1] for row in connection.execute('PRAGMA table_info(confirmed_marks)')}
        if 'audience' not in columns:
            connection.execute(
                "ALTER TABLE confirmed_marks ADD COLUMN audience TEXT NOT NULL DEFAULT 'public'"
            )

    def find(self, identity: OriginalIdentity) -> ConfirmedMark | None:
        row = self.connection.execute('''
            SELECT sequence, stroke_json, reference_json, confirmation_id, audience
            FROM confirmed_marks WHERE lesson = ? AND desk = ? AND original = ?
        ''', identity.key()).fetchone()
        return self._load(identity, row)

    def by_sequence(self, lesson: str, desk: str, sequence: int) -> ConfirmedMark | None:
        row = self.connection.execute('''
            SELECT original, stroke_json, reference_json, confirmation_id, audience
            FROM confirmed_marks WHERE lesson = ? AND desk = ? AND sequence = ?
        ''', (lesson, desk, sequence)).fetchone()
        if row is None:
            return None
        return self._load(OriginalIdentity(lesson, desk, row[0]), (sequence, *row[1:]))

    def _load(self, identity: OriginalIdentity, row) -> ConfirmedMark | None:
        if row is None:
            return None
        sequence, stroke_json, reference_json, confirmation_id, audience = row
        reference = None
        if reference_json is not None:
            reference = OriginalIdentity.from_wire(json.loads(reference_json))
        stroke = normalize_stroke(json.loads(stroke_json), self.layout)
        return ConfirmedMark(identity, sequence, stroke, reference, confirmation_id, audience)

    def next_sequence(self, lesson: str, desk: str) -> int:
        last, = self.connection.execute('''
            SELECT COALESCE(MAX(sequence), 0) FROM confirmed_marks WHERE lesson = ? AND desk = ?
        ''', (lesson, desk)).fetchone()
        return last + 1

    def append(self, mark: ConfirmedMark) -> None:
        reference_json = None
        if mark.reference is not None:
            reference_json = canonical_json(mark.reference.payload())
        self.connection.execute('''
            INSERT INTO confirmed_marks
                (lesson, desk, original, sequence, stroke_json, reference_json, confirmation_id, audience)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            *mark.identity.key(), mark.sequence, canonical_json(mark.stroke.payload()),
            reference_json, mark.confirmation_id, mark.audience,
        ))
