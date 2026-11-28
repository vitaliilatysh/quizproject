-- Refresh only complete, unchanged V1 examples. Edited quizzes, extra questions,
-- changed answers and conflicting names exclude the whole quiz from this update.
CREATE TEMPORARY TABLE demo_quiz_changes
(
  id INTEGER PRIMARY KEY, old_name VARCHAR(50), new_name VARCHAR(50),
  minutes INTEGER, subject_id INTEGER, new_subject_id INTEGER,
  question_count INTEGER, answer_count INTEGER
);
INSERT INTO demo_quiz_changes VALUES
  (1, 'Test1', 'Java: основи мови', 5, 1, 1, 3, 12),
  (2, 'Test2', 'Java: масиви', 3, 1, 2, 2, 8);

CREATE TEMPORARY TABLE demo_question_changes
(
  id INTEGER PRIMARY KEY, quiz_id INTEGER,
  old_text VARCHAR(250), new_text VARCHAR(250)
);
INSERT INTO demo_question_changes VALUES
  (1, 1, 'Question1', 'Які з наведених типів є примітивними в Java?'),
  (2, 1, 'Question2', 'Які твердження про JVM правильні?'),
  (3, 1, 'Question3', 'Який метод є точкою входу звичайного Java-застосунку?'),
  (4, 2, 'Question1', 'Які твердження про масиви в Java правильні?'),
  (5, 2, 'Question2', 'Які вирази коректні для int[] a = {2, 4, 6}?');

CREATE TEMPORARY TABLE demo_answer_changes
(
  id INTEGER PRIMARY KEY, question_id INTEGER, correct BOOLEAN,
  old_text VARCHAR(50), new_text VARCHAR(50)
);
INSERT INTO demo_answer_changes VALUES
  (1, 1, TRUE, 'correct', 'int'),
  (2, 1, FALSE, 'no', 'String'),
  (3, 1, TRUE, 'correct', 'boolean'),
  (4, 1, TRUE, 'correct', 'double'),
  (5, 2, TRUE, 'correct', 'Виконує байткод'),
  (6, 2, TRUE, 'correct', 'Керує пам’яттю застосунку'),
  (7, 2, FALSE, 'no', 'Компілює Java безпосередньо у JavaScript'),
  (8, 2, FALSE, 'no', 'Працює лише в Linux'),
  (9, 3, TRUE, 'correct', 'public static void main(String[] args)'),
  (10, 3, FALSE, 'no', 'public void start()'),
  (11, 3, FALSE, 'no', 'private static int main()'),
  (12, 3, FALSE, 'no', 'public static void run(String[] args)'),
  (13, 4, TRUE, 'correct', 'Розмір задається під час створення'),
  (14, 4, TRUE, 'correct', 'Індексація починається з нуля'),
  (15, 4, FALSE, 'no', 'Розмір змінюється після додавання елемента'),
  (16, 4, FALSE, 'no', 'Усі елементи мають різні типи'),
  (17, 5, TRUE, 'correct', 'a.length == 3'),
  (18, 5, TRUE, 'correct', 'a[0] == 2'),
  (19, 5, TRUE, 'correct', 'a[2] == 6'),
  (20, 5, FALSE, 'no', 'a[3] == 6');

CREATE TEMPORARY TABLE demo_eligible_quizzes (id INTEGER PRIMARY KEY);

-- Keep the content changes atomic. V4 attempt snapshots and stored scores are
-- deliberately untouched; answer ids and correctness also remain the same.
START TRANSACTION;
INSERT INTO demo_eligible_quizzes
SELECT quiz.id
FROM quizzes quiz
JOIN demo_quiz_changes expected ON expected.id = quiz.id
JOIN subjects original_subject ON original_subject.id = quiz.subject_id
JOIN subjects target_subject ON target_subject.id = expected.new_subject_id
JOIN levels level ON level.id = quiz.level_id
WHERE CAST(quiz.name AS BINARY) = CAST(expected.old_name AS BINARY)
  AND quiz.time_to_pass = expected.minutes
  AND quiz.subject_id = expected.subject_id
  AND CAST(original_subject.name AS BINARY) = CAST('Java Basics' AS BINARY)
  AND quiz.level_id = 1 AND CAST(level.level AS BINARY) = CAST('low' AS BINARY)
  AND CAST(target_subject.name AS BINARY) = CAST(
    CASE expected.new_subject_id WHEN 1 THEN 'Java Basics' ELSE 'Java Array' END AS BINARY)
  AND NOT EXISTS (SELECT 1 FROM quizzes other WHERE other.name = expected.new_name AND other.id <> quiz.id)
  AND (SELECT COUNT(*) FROM questions question WHERE question.quiz_id = quiz.id) = expected.question_count
  AND (SELECT COUNT(*) FROM answers answer JOIN questions question ON question.id = answer.question_id
       WHERE question.quiz_id = quiz.id) = expected.answer_count
  AND (SELECT COUNT(*)
       FROM questions question
       JOIN demo_question_changes original_question
         ON original_question.id = question.id AND original_question.quiz_id = question.quiz_id
        AND CAST(original_question.old_text AS BINARY) = CAST(question.question AS BINARY)
       JOIN answers answer ON answer.question_id = question.id
       JOIN demo_answer_changes original_answer
         ON original_answer.id = answer.id AND original_answer.question_id = question.id
        AND original_answer.correct = answer.correct
        AND CAST(original_answer.old_text AS BINARY) = CAST(answer.answer AS BINARY)
       WHERE question.quiz_id = quiz.id) = expected.answer_count;

UPDATE answers answer
JOIN demo_answer_changes replacement ON replacement.id = answer.id
JOIN questions question ON question.id = answer.question_id
JOIN demo_eligible_quizzes eligible ON eligible.id = question.quiz_id
SET answer.answer = replacement.new_text;

UPDATE questions question
JOIN demo_question_changes replacement ON replacement.id = question.id
JOIN demo_eligible_quizzes eligible ON eligible.id = question.quiz_id
SET question.question = replacement.new_text;

UPDATE quizzes quiz
JOIN demo_quiz_changes replacement ON replacement.id = quiz.id
JOIN demo_eligible_quizzes eligible ON eligible.id = quiz.id
SET quiz.name = replacement.new_name, quiz.subject_id = replacement.new_subject_id;
COMMIT;

DROP TEMPORARY TABLE demo_eligible_quizzes;
DROP TEMPORARY TABLE demo_answer_changes;
DROP TEMPORARY TABLE demo_question_changes;
DROP TEMPORARY TABLE demo_quiz_changes;
