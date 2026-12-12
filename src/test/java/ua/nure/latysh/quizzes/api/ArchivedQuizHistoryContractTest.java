package ua.nure.latysh.quizzes.api;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminModels.QuizRequest;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminService;


import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.put;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/** Catalogue lifecycle changes must not rewrite a student's issued or completed attempt. */
class ArchivedQuizHistoryContractTest extends ApiContractTestBase {
    @Autowired
    private QuizAdminService quizzes;

    @Test
    void archivingHidesTheQuizButKeepsAnIssuedAttemptCompletableAndReported() throws Exception {
        String student = login("student", "secret123", "192.0.2.170");
        String admin = login("admin", "secret123", "192.0.2.171");
        int quizId = createQuiz("Archived issued quiz");
        int questionId = createQuestion(quizId);
        int answerId = jdbcTemplate.queryForObject(
                "SELECT MIN(id) FROM answers WHERE question_id = ?", Integer.class, questionId);
        int attemptId = attemptService.start(quizId, "student").attemptId();
        try {
            quizzes.updateQuiz(quizId, new QuizRequest("Renamed catalogue quiz", 1, 1, 5));
            mockMvc.perform(delete("/api/v1/admin/quizzes/{id}", quizId).with(from("192.0.2.171"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(admin)))
                    .andExpect(status().isNoContent());
            assertThat(jdbcTemplate.queryForObject(
                    "SELECT archived FROM quizzes WHERE id = ?", Boolean.class, quizId)).isTrue();
            assertThat(quizQueryService.findAll(null, null, org.springframework.data.domain.Pageable.unpaged())
                    .getContent()).noneMatch(quiz -> quiz.id() == quizId);
            mockMvc.perform(get("/api/v1/quizzes/{id}", quizId).with(from("192.0.2.170")))
                    .andExpect(status().isNotFound());
            mockMvc.perform(post("/api/v1/quizzes/{id}/attempts", quizId).with(from("192.0.2.170"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(student)))
                    .andExpect(status().isNotFound());
            mockMvc.perform(post("/api/v1/attempts/{id}/complete", attemptId).with(from("192.0.2.170"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(student))
                            .contentType(MediaType.APPLICATION_JSON)
                            .content("{\"answerIds\":[%d]}".formatted(answerId)))
                    .andExpect(status().isOk()).andExpect(jsonPath("$.score").value(100));
            mockMvc.perform(get("/api/v1/attempts/{id}", attemptId).with(from("192.0.2.170"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(student)))
                    .andExpect(status().isOk()).andExpect(jsonPath("$.completed").value(true))
                    .andExpect(jsonPath("$.questions[0].text").value("Historical question"));
            mockMvc.perform(get("/api/v1/results/me").with(from("192.0.2.170"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(student)))
                    .andExpect(status().isOk())
                    .andExpect(jsonPath("$[0].attemptId").value(attemptId))
                    .andExpect(jsonPath("$[0].quizName").value("Archived issued quiz"));
            mockMvc.perform(get("/api/v1/admin/results").with(from("192.0.2.171"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(admin)))
                    .andExpect(status().isOk())
                    .andExpect(jsonPath("$[0].attemptId").value(attemptId))
                    .andExpect(jsonPath("$[0].quizName").value("Archived issued quiz"));
            assertThat(jdbcTemplate.queryForList(
                    "SELECT answer_id FROM attempt_questions WHERE attempt_id = ? AND selected = TRUE",
                    Integer.class, attemptId)).containsExactly(answerId);
        } finally {
            removeFixture(quizId);
        }
    }

    @Test
    void archivedCatalogueEntriesCannotBeEditedOrUsedForNewQuestions() throws Exception {
        String admin = login("admin", "secret123", "192.0.2.172");
        int quizId = createQuiz("Read-only archived quiz");
        int questionId = createQuestion(quizId);
        quizzes.deleteQuiz(quizId);
        try {
            assertThat(quizzes.quizzes(org.springframework.data.domain.Pageable.unpaged()).getContent())
                    .noneMatch(quiz -> quiz.id() == quizId);
            mockMvc.perform(put("/api/v1/admin/quizzes/{id}", quizId).with(from("192.0.2.172"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(admin))
                            .contentType(MediaType.APPLICATION_JSON)
                            .content("{\"name\":\"Changed\",\"subjectId\":1,\"levelId\":1,\"timeToPassMinutes\":5}"))
                    .andExpect(status().isNotFound());
            mockMvc.perform(delete("/api/v1/admin/quizzes/{id}", quizId).with(from("192.0.2.172"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(admin)))
                    .andExpect(status().isNotFound());
            mockMvc.perform(get("/api/v1/admin/quizzes/{id}/questions", quizId).with(from("192.0.2.172"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(admin)))
                    .andExpect(status().isNotFound());
            mockMvc.perform(post("/api/v1/admin/quizzes/{id}/questions", quizId).with(from("192.0.2.172"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(admin))
                            .contentType(MediaType.APPLICATION_JSON).content(questionBody()))
                    .andExpect(status().isNotFound());
            mockMvc.perform(put("/api/v1/admin/questions/{id}", questionId).with(from("192.0.2.172"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(admin))
                            .contentType(MediaType.APPLICATION_JSON).content(questionBody()))
                    .andExpect(status().isNotFound());
            mockMvc.perform(delete("/api/v1/admin/questions/{id}", questionId).with(from("192.0.2.172"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(admin)))
                    .andExpect(status().isNotFound());
        } finally {
            removeFixture(quizId);
        }
    }

    @Test
    void completedAnswersSurviveEditingAndDeletingTheirCatalogueQuestion() throws Exception {
        String admin = login("admin", "secret123", "192.0.2.173");
        int quizId = createQuiz("Completed immutable history");
        int questionId = createQuestion(quizId);
        var answerIds = jdbcTemplate.queryForList(
                "SELECT id FROM answers WHERE question_id = ? ORDER BY id", Integer.class, questionId);
        int attemptId = attemptService.start(quizId, "student").attemptId();
        try {
            attemptService.complete(attemptId, "student", java.util.Set.of(answerIds.getFirst(), answerIds.get(1)));
            String snapshotSql = "SELECT question_id, question_text, answer_id, answer_text, correct, selected"
                    + " FROM attempt_questions WHERE attempt_id = ? ORDER BY answer_id";
            var before = jdbcTemplate.queryForList(snapshotSql, attemptId);
            assertThat(before).hasSize(4);
            assertThat(jdbcTemplate.queryForObject(
                    "SELECT COUNT(*) FROM attempt_questions WHERE attempt_id = ? AND selected = TRUE",
                    Integer.class, attemptId)).isEqualTo(2);
            assertThat(jdbcTemplate.queryForObject(
                    "SELECT COUNT(*) FROM attempt_questions WHERE attempt_id = ? AND selected = FALSE",
                    Integer.class, attemptId)).isEqualTo(2);
            mockMvc.perform(put("/api/v1/admin/questions/{id}", questionId).with(from("192.0.2.173"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(admin))
                            .contentType(MediaType.APPLICATION_JSON).content(questionBody()))
                    .andExpect(status().isOk());
            mockMvc.perform(delete("/api/v1/admin/questions/{id}", questionId).with(from("192.0.2.173"))
                            .header(HttpHeaders.AUTHORIZATION, bearer(admin)))
                    .andExpect(status().isNoContent());
            assertThat(jdbcTemplate.queryForList(snapshotSql, attemptId)).isEqualTo(before);
            assertThat(jdbcTemplate.queryForObject(
                    "SELECT COUNT(*) FROM answers WHERE question_id = ?", Integer.class, questionId)).isZero();
            assertThat(jdbcTemplate.queryForObject(
                    "SELECT score FROM attempts WHERE id = ?", Integer.class, attemptId)).isZero();
            quizzes.deleteQuiz(quizId);
            assertThat(jdbcTemplate.queryForList(snapshotSql, attemptId)).isEqualTo(before);
        } finally {
            removeFixture(quizId);
        }
    }

    private int createQuiz(String name) {
        return quizzes.createQuiz(new QuizRequest(name, 1, 1, 5)).id();
    }

    @Test
    void archiveIsExcludedFromSearchPaginationAndSubjectTotals() {
        var before = quizQueryService.summary();
        jdbcTemplate.update("INSERT INTO subjects (name) VALUES ('Archive-only subject')");
        int subjectId = jdbcTemplate.queryForObject(
                "SELECT id FROM subjects WHERE name = 'Archive-only subject'", Integer.class);
        int quizId = quizzes.createQuiz(new QuizRequest("Archive-only catalogue quiz", subjectId, 1, 5)).id();
        createQuestion(quizId);
        try {
            assertThat(quizQueryService.summary().totalQuizzes()).isEqualTo(before.totalQuizzes() + 1);
            assertThat(quizQueryService.summary().totalSubjects()).isEqualTo(before.totalSubjects() + 1);
            var page = org.springframework.data.domain.PageRequest.of(0, 1);
            assertThat(quizQueryService.findAll("Archive-only catalogue", null, page).getTotalElements()).isEqualTo(1);
            quizzes.deleteQuiz(quizId);
            assertThat(quizQueryService.findAll("Archive-only catalogue", null, page).getTotalElements()).isZero();
            assertThat(quizQueryService.summary()).isEqualTo(before);
        } finally {
            removeFixture(quizId);
            jdbcTemplate.update("DELETE FROM subjects WHERE id = ?", subjectId);
        }
    }

    private int createQuestion(int quizId) {
        jdbcTemplate.update("INSERT INTO questions (question, quiz_id) VALUES ('Historical question', ?)", quizId);
        int id = jdbcTemplate.queryForObject("SELECT MAX(id) FROM questions WHERE quiz_id = ?", Integer.class, quizId);
        jdbcTemplate.update("INSERT INTO answers (answer, correct, question_id) VALUES"
                + " ('Original correct', TRUE, ?), ('Wrong 1', FALSE, ?),"
                + " ('Wrong 2', FALSE, ?), ('Wrong 3', FALSE, ?)", id, id, id, id);
        return id;
    }

    private void removeFixture(int quizId) {
        jdbcTemplate.update("DELETE FROM attempt_questions WHERE attempt_id IN"
                + " (SELECT id FROM attempts WHERE quiz_id = ?)", quizId);
        jdbcTemplate.update("DELETE FROM attempts WHERE quiz_id = ?", quizId);
        jdbcTemplate.update("DELETE FROM answers WHERE question_id IN (SELECT id FROM questions WHERE quiz_id = ?)", quizId);
        jdbcTemplate.update("DELETE FROM questions WHERE quiz_id = ?", quizId);
        jdbcTemplate.update("DELETE FROM quizzes WHERE id = ?", quizId);
    }

    private static String questionBody() {
        return """
                {"text":"Changed question","answers":[{"text":"One","correct":true},
                {"text":"Two","correct":false},{"text":"Three","correct":false},{"text":"Four","correct":false}]}
                """;
    }
}
