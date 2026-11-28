import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from demo import HttpFailure, handout_input, identity, lesson_input, mark_input, running_service

LESSON = 'practice-wall'
OTHER = 'evening-wall'
ANSWER = 'teacher-A2'
ANSWER_TEXT = 'teacher-only-answer'
ANSWER_POINTS = [[5, 4], [5, 5]]


def check_no_teacher(value):
    if isinstance(value, str):
        if ANSWER in value or ANSWER_TEXT in value:
            raise AssertionError('Teacher-only identity or text leaked into practice material')
    elif isinstance(value, dict):
        for key, part in value.items():
            check_no_teacher(key)
            check_no_teacher(part)
    elif isinstance(value, list):
        if value in ANSWER_POINTS:
            raise AssertionError('Teacher-only coordinates leaked into practice material')
        for part in value:
            check_no_teacher(part)


class PracticeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix='mural-practice-test-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.servers = ExitStack()
        self.addCleanup(self.servers.close)

    def teacher(self):
        return self.servers.enter_context(running_service(self.root / 'teacher.sqlite3'))

    def desk(self):
        return self.servers.enter_context(running_service(self.root / 'desk.sqlite3'))

    def seed(self, client, lesson=LESSON, practice=True):
        client.post('/lessons', lesson_input(lesson))
        client.post('/marks', mark_input('A', 'A1', lesson=lesson))
        answer = mark_input('A', ANSWER, lesson=lesson, stroke={
            'kind': 'line', 'points': ANSWER_POINTS, 'text': ANSWER_TEXT,
        })
        if practice:
            answer['audience'] = 'teacher'
        client.post('/marks', answer)
        client.post('/marks', mark_input('B', 'B1', lesson=lesson, reference=identity('A', ANSWER, lesson),
                                        stroke={'kind': 'note', 'points': [[3, 2]], 'text': '沿叶脉收笔'}))
        client.post('/marks', mark_input('A', 'A3', lesson=lesson))
        return answer

    def assert_error(self, status, operation, *args, **kwargs):
        with self.assertRaises(HttpFailure) as caught:
            operation(*args, **kwargs)
        self.assertEqual(status, caught.exception.status)
        check_no_teacher(str(caught.exception))

    def test_audience_replay_and_conflict(self):
        teacher = self.teacher()
        answer = self.seed(teacher)
        self.assertEqual(teacher.post('/marks', answer), teacher.post('/marks', answer))
        replay = dict(answer)
        replay.pop('audience')
        self.assert_error(409, teacher.post, '/marks', replay)
        self.assert_error(409, teacher.post, '/marks', {**answer, 'audience': 'public'})
        self.assert_error(400, teacher.post, '/marks', {**mark_input('A', 'A4', lesson=LESSON), 'audience': 'class'})
        public = mark_input('A', 'A5', lesson=LESSON)
        self.assertEqual(teacher.post('/marks', public), teacher.post('/marks', {**public, 'audience': 'public'}))

    def test_range_and_public_deliveries(self):
        teacher = self.teacher()
        self.seed(teacher)
        request = handout_input('leaves', 0, 'B1', LESSON)
        scope = {'lesson': LESSON, 'selected': request['selected']}
        exported = teacher.post('/practice/range', scope)
        check_no_teacher(exported)
        self.assertEqual({'original': 'A1', 'sequence': 1}, exported['range']['left'][0])
        self.assertEqual([{'original': 'B1', 'sequence': 1}], exported['range']['right'])
        self.assertEqual(1, len(exported['range']['left']))
        self.assert_error(400, teacher.post, '/practice/range',
                          {'lesson': LESSON, 'selected': {'left': ANSWER, 'right': 0}})
        self.assert_error(404, teacher.post, '/practice/range',
                          {'lesson': LESSON, 'selected': {'left': 'Z9', 'right': 0}})
        self.assert_error(404, teacher.get, '/practice/deliveries', **identity('A', ANSWER, LESSON))
        b1 = teacher.get('/practice/deliveries', **identity('B', 'B1', LESSON))
        self.assertIsNone(b1['reference'])
        check_no_teacher(b1)
        self.assertEqual(b1['stroke']['text'], '沿叶脉收笔')

    def test_pending_then_issue_and_readback(self):
        teacher = self.teacher()
        self.seed(teacher)
        scope = {'lesson': LESSON, 'selected': {'left': 0, 'right': 'B1'}}
        evidence = teacher.post('/practice/range', scope)
        b1 = teacher.get('/practice/deliveries', **identity('B', 'B1', LESSON))
        a3 = teacher.get('/practice/deliveries', **identity('A', 'A3', LESSON))
        a1 = teacher.get('/practice/deliveries', **identity('A', 'A1', LESSON))
        self.servers.close()

        desk = self.desk()
        desk.post('/lessons', lesson_input(LESSON))
        desk.post('/lessons', lesson_input(OTHER))
        desk.post('/practice/ranges', evidence)
        desk.post('/practice/receipts', b1)
        desk.post('/practice/receipts', a3)
        request = handout_input('leaves', 0, 'B1', LESSON)
        missing_mark = desk.post('/practice/handouts', request)
        self.assertEqual('pending', missing_mark['status'])
        check_no_teacher(missing_mark)
        self.assert_error(409, desk.post, '/practice/handouts', handout_input('leaves', 'A3', 'B1', LESSON))

        self.servers.close()
        desk = self.desk()
        self.assertEqual(missing_mark, desk.get('/practice/handouts', lesson=LESSON, handout='leaves'))
        receipt = desk.post('/practice/receipts', a1)
        self.assertEqual({'lesson': LESSON, 'desk': 'A', 'original': 'A1'}, receipt['identity'])
        check_no_teacher(receipt)
        self.assertEqual(receipt, desk.post('/practice/receipts', a1))
        issued = desk.post('/practice/handouts', request)
        check_no_teacher(issued)
        self.assertEqual('issued', issued['status'])
        self.assertEqual({'left': 'A1', 'right': 'B1'}, issued['ends'])
        self.assertEqual([['A1'], ['B1']], [[mark['original'] for mark in plate['marks']]
                                             for plate in issued['plates']])
        self.assertEqual([
            {'side': 'left', 'sequence': 1, 'identity': identity('A', 'A1', LESSON)},
            {'side': 'right', 'sequence': 1, 'identity': identity('B', 'B1', LESSON)},
        ], issued['origins'])

        self.servers.close()
        desk = self.desk()
        self.assertEqual(issued, desk.get('/practice/handouts', lesson=LESSON, handout='leaves'))
        self.assertEqual(issued, desk.post('/practice/handouts', request))

    def test_evidence_is_scoped_to_selection(self):
        teacher = self.teacher()
        self.seed(teacher)
        self.seed(teacher, OTHER)
        narrow = teacher.post('/practice/range', {'lesson': LESSON, 'selected': {'left': 0, 'right': 'B1'}})
        wide = teacher.post('/practice/range', {'lesson': LESSON, 'selected': {'left': 'A1', 'right': 'B1'}})
        other = teacher.post('/practice/range', {'lesson': OTHER, 'selected': {'left': 'A1', 'right': 'B1'}})
        pieces = [teacher.get('/practice/deliveries', **identity(station, original, LESSON))
                  for station, original in [('A', 'A1'), ('B', 'B1')]]
        self.servers.close()

        desk = self.desk()
        desk.post('/lessons', lesson_input(LESSON))
        desk.post('/lessons', lesson_input(OTHER))
        desk.post('/practice/ranges', other)
        for piece in pieces:
            desk.post('/practice/receipts', piece)
        both = handout_input('both', 'A1', 'B1', LESSON)
        self.assertEqual('pending', desk.post('/practice/handouts', both)['status'])
        desk.post('/practice/ranges', narrow)
        self.assertEqual('pending', desk.post('/practice/handouts', both)['status'])
        desk.post('/practice/ranges', wide)
        self.assertEqual('issued', desk.post('/practice/handouts', both)['status'])

    def test_practice_receipt_conflicts(self):
        teacher = self.teacher()
        self.seed(teacher)
        b1 = teacher.get('/practice/deliveries', **identity('B', 'B1', LESSON))
        a1 = teacher.get('/practice/deliveries', **identity('A', 'A1', LESSON))
        self.servers.close()
        desk = self.desk()
        desk.post('/lessons', lesson_input(LESSON))
        desk.post('/practice/receipts', b1)
        self.assert_error(409, desk.post, '/practice/receipts', {**b1, 'stroke': {
            'kind': 'note', 'points': [[3, 2]], 'text': 'different',
        }})
        desk.post('/practice/receipts', a1)
        self.assert_error(409, desk.post, '/practice/receipts', {**a1, 'identity': identity('A', 'other', LESSON)})
        self.assertEqual('pending', desk.post('/practice/handouts', handout_input('waiting', 0, 'B1', LESSON))['status'])
        self.assert_error(404, desk.get, '/practice/handouts', lesson=LESSON, handout='missing')

    def test_teacher_mark_inside_prefix_is_skipped(self):
        teacher = self.teacher()
        teacher.post('/lessons', lesson_input(LESSON))
        teacher.post('/marks', mark_input('A', 'A1', lesson=LESSON))
        teacher.post('/marks', {**mark_input('A', ANSWER, lesson=LESSON, stroke={
            'kind': 'line', 'points': ANSWER_POINTS, 'text': ANSWER_TEXT,
        }), 'audience': 'teacher'})
        teacher.post('/marks', mark_input('A', 'A3', lesson=LESSON))
        scope = {'lesson': LESSON, 'selected': {'left': 'A3', 'right': 0}}
        evidence = teacher.post('/practice/range', scope)
        check_no_teacher(evidence)
        self.assertEqual(['A1', 'A3'], [entry['original'] for entry in evidence['range']['left']])
        self.assertEqual([1, 3], [entry['sequence'] for entry in evidence['range']['left']])
        pieces = [teacher.get('/practice/deliveries', **identity('A', original, LESSON)) for original in ('A1', 'A3')]
        self.servers.close()

        desk = self.desk()
        desk.post('/lessons', lesson_input(LESSON))
        desk.post('/practice/ranges', evidence)
        for piece in pieces:
            desk.post('/practice/receipts', piece)
        issued = desk.post('/practice/handouts', scope | {'handout': 'prefix'})
        check_no_teacher(issued)
        self.assertEqual([['A1', 'A3'], []], [[mark['original'] for mark in plate['marks']]
                                               for plate in issued['plates']])
        self.assertEqual({'left': 'A3', 'right': 0}, issued['ends'])

    def test_public_reference_to_teacher_is_hidden(self):
        teacher = self.teacher()
        teacher.post('/lessons', lesson_input(LESSON))
        teacher.post('/marks', mark_input('A', 'A1', lesson=LESSON))
        teacher.post('/marks', {**mark_input('A', ANSWER, lesson=LESSON, stroke={
            'kind': 'line', 'points': ANSWER_POINTS, 'text': ANSWER_TEXT,
        }), 'audience': 'teacher'})
        teacher.post('/marks', mark_input('B', 'B1', lesson=LESSON, reference=identity('A', ANSWER, LESSON)))
        evidence = teacher.post('/practice/range', {'lesson': LESSON, 'selected': {'left': 0, 'right': 'B1'}})
        self.assertEqual([{'original': 'B1', 'sequence': 1}], evidence['range']['right'])
        b1 = teacher.get('/practice/deliveries', **identity('B', 'B1', LESSON))
        self.assertIsNone(b1['reference'])
        check_no_teacher([evidence, b1])
        pieces = [b1, teacher.get('/practice/deliveries', **identity('A', 'A1', LESSON))]
        self.servers.close()

        desk = self.desk()
        desk.post('/lessons', lesson_input(LESSON))
        desk.post('/practice/ranges', evidence)
        for piece in pieces:
            desk.post('/practice/receipts', piece)
        issued = desk.post('/practice/handouts', handout_input('hidden-reference', 0, 'B1', LESSON))
        check_no_teacher(issued)
        self.assertEqual([['A1'], ['B1']], [[mark['original'] for mark in plate['marks']]
                                             for plate in issued['plates']])
        self.assertIsNone(issued['plates'][1]['marks'][0]['reference'])
        self.assertEqual({'left': 'A1', 'right': 'B1'}, issued['ends'])
