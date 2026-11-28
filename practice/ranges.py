import json
import sqlite3
from dataclasses import dataclass

from drawing.history import ConfirmedMark, MarkHistory
from freeze.selection import Selection, parse_selection
from lesson.contract import (
    BusinessError, OriginalIdentity, canonical_json, fields, identifier, invalid, stable_id, write_transaction,
)
from lesson.register import SIDES, LessonRecord, LessonRegistry


RANGE_FIELDS = ('version', 'lesson', 'selected', 'range')


@dataclass(frozen=True)
class PracticeRange:
    lesson: str
    selected: Selection
    marks: dict[str, tuple[tuple[str, int], ...]]

    def payload(self) -> dict:
        return {
            'version': 1,
            'lesson': self.lesson,
            'selected': self.selected.payload(),
            'range': {
                side: [{'original': original, 'sequence': sequence} for original, sequence in entries]
                for side, entries in self.marks.items()
            },
        }

    def public_identities(self, lesson: LessonRecord) -> set[tuple[str, str, str]]:
        return {
            (self.lesson, desk, original)
            for desk, entries in zip(lesson.desks, (self.marks[side] for side in SIDES), strict=True)
            for original, _ in entries
        }


def _require_public_selected(history: MarkHistory, identity: OriginalIdentity) -> ConfirmedMark:
    mark = history.find(identity)
    if mark is None:
        raise BusinessError(404, 'mark_not_found', 'No confirmed mark has that original number at this desk')
    if mark.audience != 'public':
        raise invalid('A practice range can only select public originals')
    return mark


def expand_prefixes(
    history: MarkHistory, lesson: LessonRecord, selection: Selection,
) -> tuple[tuple[ConfirmedMark, ...], tuple[ConfirmedMark, ...]]:
    required = [0, 0]
    for side, identity in enumerate(selection.identities(lesson)):
        if identity is not None:
            required[side] = _require_public_selected(history, identity).sequence

    prefixes = [[], []]
    while [len(prefix) for prefix in prefixes] != required:
        for side, desk in enumerate(lesson.desks):
            additions = []
            for sequence in range(len(prefixes[side]) + 1, required[side] + 1):
                mark = history.by_sequence(lesson.lesson, desk, sequence)
                if mark is None:
                    raise RuntimeError('A confirmed prefix must be complete within the lesson')
                additions.append(mark)
            for mark in additions:
                if mark.reference is None:
                    continue
                target = history.find(mark.reference)
                if target is None:
                    raise RuntimeError('A confirmed reference must target a confirmed mark')
                required[1 - side] = max(required[1 - side], target.sequence)
            prefixes[side].extend(additions)
    return tuple(prefixes[0]), tuple(prefixes[1])


def export_practice_range(connection: sqlite3.Connection, payload: dict) -> dict:
    body = fields(payload, ('lesson', 'selected'))
    lesson = LessonRegistry(connection).require(identifier(body['lesson'], 'lesson'))
    selection = parse_selection(body['selected'], lesson)
    left, right = expand_prefixes(MarkHistory(connection, lesson.layout), lesson, selection)
    marks = {
        side: tuple((mark.identity.original, mark.sequence) for mark in entries if mark.audience == 'public')
        for side, entries in zip(SIDES, (left, right), strict=True)
    }
    return PracticeRange(lesson.lesson, selection, marks).payload()


def _decode_range_marks(value) -> dict[str, tuple[tuple[str, int], ...]]:
    if not isinstance(value, dict) or set(value) != set(SIDES):
        raise invalid('A practice range needs left and right entries')
    marks = {}
    for side in SIDES:
        entries = value[side]
        if not isinstance(entries, list):
            raise invalid('Practice range entries must be arrays')
        decoded = []
        last_sequence = 0
        seen = set()
        for entry in entries:
            item = fields(entry, ('original', 'sequence'))
            original = identifier(item['original'], 'original')
            if original == '0':
                raise invalid('The original number 0 is reserved')
            sequence = item['sequence']
            if type(sequence) is not int or not 1 <= sequence <= 2**63 - 1:
                raise invalid('Practice range sequences must be positive integers')
            if sequence <= last_sequence:
                raise invalid('Practice range entries must follow each desk sequence')
            if original in seen:
                raise invalid('Practice range entries must not repeat an original')
            decoded.append((original, sequence))
            last_sequence = sequence
            seen.add(original)
        marks[side] = tuple(decoded)
    return marks


def decode_practice_range(value, lesson: LessonRecord) -> PracticeRange:
    body = fields(value, RANGE_FIELDS)
    if type(body['version']) is not int or body['version'] != 1:
        raise invalid('Unsupported practice range version')
    if identifier(body['lesson'], 'lesson') != lesson.lesson:
        raise invalid('The practice range belongs to another lesson')
    selected = parse_selection(body['selected'], lesson)
    marks = _decode_range_marks(body['range'])
    for original, entries in zip((selected.left, selected.right), (marks['left'], marks['right']), strict=True):
        if original != 0 and original not in {entry[0] for entry in entries}:
            raise invalid('A practice range must include its selected original')
    return PracticeRange(lesson.lesson, selected, marks)


class PracticeRangeStore:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    @staticmethod
    def initialize(connection: sqlite3.Connection) -> None:
        connection.execute('''
            CREATE TABLE IF NOT EXISTS practice_ranges (
                lesson TEXT NOT NULL REFERENCES lessons(lesson),
                selection_json TEXT NOT NULL,
                range_json TEXT NOT NULL,
                range_id TEXT NOT NULL UNIQUE,
                PRIMARY KEY (lesson, selection_json)
            )
        ''')

    @staticmethod
    def range_id(lesson: str, selected: Selection) -> str:
        return stable_id('practice-range', [lesson, selected.payload()])

    def find(self, lesson: str, selected: dict) -> PracticeRange | None:
        row = self.connection.execute(
            'SELECT range_json FROM practice_ranges WHERE lesson = ? AND selection_json = ?',
            (lesson, canonical_json(selected)),
        ).fetchone()
        if row is None:
            return None
        stored = json.loads(row[0])
        return PracticeRange(
            stored['lesson'], Selection(**stored['selected']),
            {side: tuple((entry['original'], entry['sequence']) for entry in stored['range'][side])
             for side in SIDES},
        )

    def record(self, range_value: PracticeRange) -> str:
        key = (range_value.lesson, canonical_json(range_value.selected.payload()))
        encoded = canonical_json(range_value.payload())
        existing = self.connection.execute(
            'SELECT range_json FROM practice_ranges WHERE lesson = ? AND selection_json = ?', key,
        ).fetchone()
        if existing is not None:
            if existing[0] != encoded:
                raise BusinessError(409, 'range_conflict', 'This selection already has different range evidence')
        else:
            self.connection.execute('''
                INSERT INTO practice_ranges (lesson, selection_json, range_json, range_id)
                VALUES (?, ?, ?, ?)
            ''', (*key, encoded, self.range_id(range_value.lesson, range_value.selected)))
        return self.range_id(range_value.lesson, range_value.selected)


def receive_practice_range(connection: sqlite3.Connection, payload: dict) -> dict:
    body = fields(payload, RANGE_FIELDS)
    lesson = LessonRegistry(connection).require(identifier(body['lesson'], 'lesson'))
    with write_transaction(connection):
        range_value = decode_practice_range(body, lesson)
        range_id = PracticeRangeStore(connection).record(range_value)
        return {
            'status': 'received',
            'range_id': range_id,
            'lesson': range_value.lesson,
            'selected': range_value.selected.payload(),
        }
