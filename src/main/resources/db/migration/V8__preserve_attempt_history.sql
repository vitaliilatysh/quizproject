-- Additive migration: retain legacy results for older readers and copy the
-- history still available into the independent attempt snapshot.
ALTER TABLE quizzes ADD COLUMN archived BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE attempts ADD COLUMN quiz_name VARCHAR(50) NULL;
ALTER TABLE attempt_questions ADD COLUMN selected BOOLEAN NULL;

UPDATE attempts attempt
JOIN quizzes quiz ON quiz.id = attempt.quiz_id
SET attempt.quiz_name = quiz.name;

-- V4 only copied open attempts. Copy any remaining legacy attempts from the
-- catalogue that is still available; previously deleted history cannot be recovered.
INSERT INTO attempt_questions (attempt_id, question_id, question_text, answer_id, answer_text, correct)
SELECT attempt.id, question.id, question.question, answer.id, answer.answer, COALESCE(answer.correct, FALSE)
FROM attempts attempt
JOIN questions question ON question.quiz_id = attempt.quiz_id
JOIN answers answer ON answer.question_id = question.id
LEFT JOIN attempt_questions existing ON existing.attempt_id = attempt.id
WHERE existing.id IS NULL;

-- A surviving legacy row proves a selection. Missing rows do not prove an
-- unchecked answer: older catalogue deletes may already have removed them.
UPDATE attempt_questions snapshot
JOIN results legacy ON legacy.attempt_id = snapshot.attempt_id AND legacy.answer_id = snapshot.answer_id
SET snapshot.selected = TRUE;
