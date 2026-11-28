import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from demo import HttpFailure, handout_input, identity, lesson_input, mark_input, plate_originals, running_service


LESSON = "practice-wall"
OTHER = "evening-wall"
ANSWER = "teacher-A2"
ANSWER_TEXT = "teacher-only-answer"
ANSWER_POINTS = [[5, 4], [5, 5]]


def seed_teacher(client, lesson, practice):
    client.post("/lessons", lesson_input(lesson))
    client.post("/marks", mark_input("A", "A1", lesson=lesson))
    answer = mark_input("A", ANSWER, lesson=lesson, stroke={
        "kind": "line", "points": ANSWER_POINTS, "text": ANSWER_TEXT,
    })
    if practice:
        answer["audience"] = "teacher"
    client.post("/marks", answer)
    client.post("/marks", mark_input("B", "B1", lesson=lesson, reference=identity("A", ANSWER, lesson),
                                    stroke={"kind": "note", "points": [[3, 2]], "text": "沿叶脉收笔"}))
    client.post("/marks", mark_input("A", "A3", lesson=lesson))
    return answer


def check_equal(actual, expected):
    if actual != expected:
        raise AssertionError(f"Expected {expected!r}, got {actual!r}")


def expect_http(status, action, *args, **kwargs):
    try:
        action(*args, **kwargs)
    except HttpFailure as exc:
        check_equal(exc.status, status)
        return str(exc)
    raise AssertionError(f"Expected HTTP {status}")


def check_public(value):
    if isinstance(value, str):
        if ANSWER in value or ANSWER_TEXT in value:
            raise AssertionError("Teacher-only identity or text in practice material")
    elif isinstance(value, dict):
        for key, part in value.items():
            check_public(key)
            check_public(part)
    elif isinstance(value, list):
        if value in ANSWER_POINTS:
            raise AssertionError("Teacher-only coordinates in practice material")
        for part in value:
            check_public(part)


def original_case(teacher_db, desk_db):
    request = handout_input("control", 0, "B1", LESSON)
    with running_service(teacher_db) as teacher, running_service(desk_db) as desk:
        seed_teacher(teacher, LESSON, practice=False)
        desk.post("/lessons", lesson_input(LESSON))
        for station, original in [("B", "B1"), ("A", "A3"), ("A", "A1")]:
            desk.post("/receipts", teacher.get("/deliveries", **identity(station, original, LESSON)))
            check_equal(desk.post("/handouts", request)["status"], "pending")
        desk.post("/receipts", teacher.get("/deliveries", **identity("A", ANSWER, LESSON)))
        issued = desk.post("/handouts", request)
        check_equal(issued["status"], "issued")
        check_equal(plate_originals(issued), [["A1", ANSWER], ["B1"]])
    with running_service(desk_db) as desk:
        check_equal(desk.get("/handouts", lesson=LESSON, handout="control"), issued)
    return {"before_answer": "pending", "after_answer": issued["status"], "plates": plate_originals(issued)}


def practice_case(teacher_db, desk_db):
    request = handout_input("leaves", 0, "B1", LESSON)
    both = handout_input("both", "A1", "B1", LESSON)
    route = "/practice/handouts"
    with running_service(teacher_db) as teacher:
        answer = seed_teacher(teacher, LESSON, practice=True)
        seed_teacher(teacher, OTHER, practice=True)
    with running_service(teacher_db) as teacher:
        expect_http(409, teacher.post, "/marks", {**answer, "audience": "public"})
        answer_query = identity("A", ANSWER, LESSON)
        denied = expect_http(404, teacher.get, "/practice/deliveries", **answer_query)
        check_public(denied)
        check_equal(teacher.get("/deliveries", **answer_query)["stroke"], answer["stroke"])
        scope = {"lesson": LESSON, "selected": request["selected"]}
        both_scope = {"lesson": LESSON, "selected": both["selected"]}
        correct = teacher.post("/practice/range", scope)
        both_evidence = teacher.post("/practice/range", both_scope)
        other = teacher.post("/practice/range", {**both_scope, "lesson": OTHER})
        empty = teacher.post("/practice/range", {**scope, "selected": {"left": 0, "right": 0}})
        a1, b1, a3 = [teacher.get("/practice/deliveries", **identity(station, original, LESSON))
                      for station, original in [("A", "A1"), ("B", "B1"), ("A", "A3")]]
    check_public([correct, both_evidence, other, empty, a1, b1, a3])

    with running_service(desk_db) as desk:
        for lesson in (LESSON, OTHER):
            desk.post("/lessons", lesson_input(lesson))
        for evidence in (other, empty):
            check_public(desk.post("/practice/ranges", evidence))
        for piece in (b1, a3):
            check_public(desk.post("/practice/receipts", piece))
        pending = desk.post(route, request)
        check_equal(pending["status"], "pending")
        check_public(pending)
        check_public(desk.post("/practice/ranges", correct))
        waiting = desk.post(route, request)
        check_equal(waiting["status"], "pending")
        check_public(waiting)
        changed = handout_input("leaves", "A3", "B1", LESSON)
        expect_http(409, desk.post, route, changed)

    with running_service(desk_db) as desk:
        readback = desk.get(route, lesson=LESSON, handout="leaves")
        check_equal(readback["status"], "pending")
        check_public(readback)
        receipt = desk.post("/practice/receipts", a1)
        check_public(receipt)
        issued = desk.post(route, request)
        check_public(issued)
        check_equal(issued["status"], "issued")
        check_equal(plate_originals(issued), [["A1"], ["B1"]])
        check_equal([entry["identity"] for entry in issued["origins"]],
                    [identity("A", "A1", LESSON), identity("B", "B1", LESSON)])
        wrong_scope = desk.post(route, both)
        check_public(wrong_scope)
        check_equal(wrong_scope["status"], "pending")
        check_public(desk.post("/practice/ranges", both_evidence))
        both_issued = desk.post(route, both)
        check_public(both_issued)
        check_equal(both_issued["status"], "issued")
        check_equal(plate_originals(both_issued), plate_originals(issued))
    with running_service(desk_db) as desk:
        retrieved = desk.get(route, lesson=LESSON, handout="leaves")
        check_equal(retrieved, issued)
        check_equal(desk.post(route, request), issued)
    return {"pending_without_scope": pending, "pending_without_A1": waiting,
            "pending_with_other_scopes": wrong_scope, "issued": issued, "retrieved": retrieved}


def main():
    parser = argparse.ArgumentParser(description="Exercise the mural handout request flow")
    parser.add_argument("mode", choices=("original", "practice"))
    args = parser.parse_args()
    run = original_case if args.mode == "original" else practice_case
    with TemporaryDirectory(prefix="mural-practice-") as directory:
        root = Path(directory)
        result = run(root / "teacher.sqlite3", root / "desk.sqlite3")
    if args.mode == "practice":
        expected = {"pending_without_scope": "pending", "pending_without_A1": "pending",
                    "pending_with_other_scopes": "pending", "issued_status": "issued",
                    "plates": [["A1"], ["B1"]],
                    "origins": [identity("A", "A1", LESSON), identity("B", "B1", LESSON)]}
        actual = {
            **{key: result[key]["status"] for key in
               ("pending_without_scope", "pending_without_A1", "pending_with_other_scopes")},
            "issued_status": result["issued"]["status"],
            "plates": plate_originals(result["issued"]),
            "origins": [entry["identity"] for entry in result["issued"]["origins"]],
        }
        check_equal(actual, expected)
        check_equal(result["retrieved"], result["issued"])
        check_public(result)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
