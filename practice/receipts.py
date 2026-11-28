import json
import sqlite3
from dataclasses import dataclass

from intake.edition import Delivery, decode_delivery
from intake.identity import DeliveryIdentity, decode_identity, delivery_key
from lesson.contract import BusinessError, canonical_json, fields, stable_id, write_transaction
from lesson.register import LessonRegistry


@dataclass(frozen=True)
class PracticeReceipt:
    delivery: Delivery
    receipt_id: str

    def payload(self) -> dict:
        return {
            'identity': self.delivery.identity.payload(),
            'sequence': self.delivery.sequence,
            'receipt_id': self.receipt_id,
        }


class PracticeReceiptLedger:
    def __init__(self, connection: sqlite3.Connection, lesson):
        self.connection = connection
        self.lesson = lesson

    @staticmethod
    def initialize(connection: sqlite3.Connection) -> None:
        connection.execute('''
            CREATE TABLE IF NOT EXISTS practice_receipts (
                lesson TEXT NOT NULL REFERENCES lessons(lesson),
                desk TEXT NOT NULL,
                original TEXT NOT NULL,
                sequence INTEGER NOT NULL CHECK (sequence > 0),
                delivery_json TEXT NOT NULL,
                receipt_id TEXT NOT NULL UNIQUE,
                PRIMARY KEY (lesson, desk, original),
                UNIQUE (lesson, desk, sequence)
            )
        ''')

    def _load(self, row) -> PracticeReceipt | None:
        if row is None:
            return None
        delivery_json, receipt_id = row
        return PracticeReceipt(decode_delivery(json.loads(delivery_json), self.lesson), receipt_id)

    def by_original(self, identity: DeliveryIdentity) -> PracticeReceipt | None:
        row = self.connection.execute('''
            SELECT delivery_json, receipt_id FROM practice_receipts
            WHERE lesson = ? AND desk = ? AND original = ?
        ''', delivery_key(identity)).fetchone()
        return self._load(row)

    def by_parts(self, lesson: str, desk: str, original: str) -> PracticeReceipt | None:
        row = self.connection.execute('''
            SELECT delivery_json, receipt_id FROM practice_receipts
            WHERE lesson = ? AND desk = ? AND original = ?
        ''', (lesson, desk, original)).fetchone()
        return self._load(row)

    def by_sequence(self, desk: str, sequence: int) -> PracticeReceipt | None:
        row = self.connection.execute('''
            SELECT delivery_json, receipt_id FROM practice_receipts
            WHERE lesson = ? AND desk = ? AND sequence = ?
        ''', (self.lesson.lesson, desk, sequence)).fetchone()
        return self._load(row)

    def insert(self, receipt: PracticeReceipt) -> None:
        delivery = receipt.delivery
        self.connection.execute('''
            INSERT INTO practice_receipts
                (lesson, desk, original, sequence, delivery_json, receipt_id)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (
            *delivery_key(delivery.identity), delivery.sequence,
            canonical_json(delivery.payload()), receipt.receipt_id,
        ))


def receive_practice_delivery(connection: sqlite3.Connection, payload: dict) -> dict:
    body = fields(payload, ('version', 'identity', 'sequence', 'stroke', 'reference'))
    identity = decode_identity(body['identity'])

    with write_transaction(connection):
        lesson = LessonRegistry(connection).require(identity.lesson)
        delivery = decode_delivery(body, lesson)
        ledger = PracticeReceiptLedger(connection, lesson)
        existing = ledger.by_original(identity)
        if existing is not None:
            if existing.delivery != delivery:
                raise BusinessError(409, 'delivery_conflict', 'This original was received with different content')
            return existing.payload()
        if ledger.by_sequence(identity.desk, delivery.sequence) is not None:
            raise BusinessError(409, 'sequence_conflict', 'Another original occupies the desk sequence')
        receipt = PracticeReceipt(delivery, stable_id('practice-receipt', delivery_key(identity)))
        ledger.insert(receipt)
        return receipt.payload()
