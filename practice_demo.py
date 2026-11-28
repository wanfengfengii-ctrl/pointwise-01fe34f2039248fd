"""Demonstrate the practice handout flow between a teacher desk and the handout desk."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from demo import handout_input, identity, lesson_input, mark_input, plate_originals, running_service

LESSON = "practice-wall"
ANSWER = "teacher-A2"
ANSWER_TEXT = "teacher-only-answer"
ANSWER_POINTS = [[5, 4], [5, 5]]


def no_teacher(value, where):
    if isinstance(value, str):
        if ANSWER in value or ANSWER_TEXT in value:
            raise AssertionError(f"Teacher-only identity or text in {where}: {value!r}")
    elif isinstance(value, dict):
        for key, part in value.items():
            no_teacher(key, where)
            no_teacher(part, where)
    elif isinstance(value, list):
        if value in ANSWER_POINTS:
            raise AssertionError(f"Teacher-only coordinates in {where}")
        for part in value:
            no_teacher(part, where)


def seed(client):
    client.post("/lessons", lesson_input(LESSON))
    client.post("/marks", mark_input("A", "A1", lesson=LESSON))
    client.post("/marks", {
        **mark_input("A", ANSWER, lesson=LESSON, stroke={
            "kind": "line", "points": ANSWER_POINTS, "text": ANSWER_TEXT,
        }),
        "audience": "teacher",
    })
    client.post("/marks", mark_input("B", "B1", lesson=LESSON, reference=identity("A", ANSWER, LESSON),
                                   stroke={"kind": "note", "points": [[3, 2]], "text": "沿叶脉收笔"}))
    client.post("/marks", mark_input("A", "A3", lesson=LESSON))


def run_demo(database_root: Path):
    teacher_db = database_root / "teacher.sqlite3"
    desk_db = database_root / "desk.sqlite3"
    request = handout_input("leaves", 0, "B1", LESSON)
    scope = {"lesson": LESSON, "selected": request["selected"]}

    with running_service(teacher_db) as teacher:
        seed(teacher)
        evidence = teacher.post("/practice/range", scope)
        b1 = teacher.get("/practice/deliveries", **identity("B", "B1", LESSON))
        a3 = teacher.get("/practice/deliveries", **identity("A", "A3", LESSON))
        a1 = teacher.get("/practice/deliveries", **identity("A", "A1", LESSON))
        try:
            teacher.get("/practice/deliveries", **identity("A", ANSWER, LESSON))
        except Exception as error:
            denied = str(error)
        else:
            raise AssertionError("The teacher-only answer must not be deliverable for practice")
        no_teacher(denied, "denied teacher delivery")
        no_teacher(evidence, "range evidence")

    with running_service(desk_db) as desk:
        desk.post("/lessons", lesson_input(LESSON))
        desk.post("/practice/ranges", evidence)
        desk.post("/practice/receipts", b1)
        desk.post("/practice/receipts", a3)
        missing = desk.post("/practice/handouts", request)
        if missing["status"] != "pending":
            raise AssertionError(f"Expected pending before A1 arrives, got {missing}")
        no_teacher(missing, "pending handout")

    with running_service(desk_db) as desk:
        pending_readback = desk.get("/practice/handouts", lesson=LESSON, handout="leaves")
        if pending_readback != missing:
            raise AssertionError("Reopening the handout desk changed the pending request")
        receipt = desk.post("/practice/receipts", a1)
        if desk.post("/practice/receipts", a1) != receipt:
            raise AssertionError("Resending A1 changed its practice receipt")
        issued = desk.post("/practice/handouts", request)
        if issued["status"] != "issued":
            raise AssertionError(f"Expected issue after A1 arrives, got {issued}")
        if plate_originals(issued) != [["A1"], ["B1"]]:
            raise AssertionError(f"Expected only public A1 and B1, got {plate_originals(issued)}")
        if [entry["identity"] for entry in issued["origins"]] != [
            identity("A", "A1", LESSON), identity("B", "B1", LESSON),
        ]:
            raise AssertionError(f"Unexpected origins {issued['origins']}")
        no_teacher(issued, "issued handout")

    with running_service(desk_db) as desk:
        retrieved = desk.get("/practice/handouts", lesson=LESSON, handout="leaves")
        if retrieved != issued or desk.post("/practice/handouts", request) != issued:
            raise AssertionError("Reopening the handout desk did not return the original issue")

    record = {
        "case_id": "P1.practice_pending_public_supplement_issue",
        "input": {"selected": request["selected"], "evidence": evidence["range"]},
        "expected": {"pending": "pending", "issued": "issued", "ends": {"left": "A1", "right": "B1"},
                     "plates": [["A1"], ["B1"]]},
        "actual": {"pending": missing["status"], "issued": issued["status"], "ends": issued["ends"],
                   "plates": plate_originals(issued)},
        "origins": [entry["identity"] for entry in issued["origins"]],
        "teacher_delivery_denied": denied,
    }
    print("POINTWISE_SCENARIO " + json.dumps(record, ensure_ascii=False, separators=(",", ":")))
    print(json.dumps({"pending": missing, "issued": issued, "retrieved": retrieved},
                     ensure_ascii=False, sort_keys=True))


def main():
    with TemporaryDirectory(prefix="mural-practice-demo-") as directory:
        run_demo(Path(directory))


if __name__ == "__main__":
    main()
