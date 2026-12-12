package ua.nure.latysh.quizzes.api;

import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.mysql.MySQLContainer;

import static org.assertj.core.api.Assertions.assertThat;

/** Upgrade real V7 data, retaining available selections without fabricating lost history. */
@Testcontainers
class AttemptHistoryMigrationIntegrationTest {
    @Container
    private static final MySQLContainer MYSQL = new MySQLContainer("mysql:8.4")
            .withDatabaseName("tests_db").withUsername("quiz").withPassword("quiz-password");

    @Test
    void upgradesCompletedAndSnapshottedAttemptsWithoutRewritingOrDeletingHistory() {
        migration().target("7").load().migrate();
        var jdbc = new JdbcTemplate(new DriverManagerDataSource(
                MYSQL.getJdbcUrl(), MYSQL.getUsername(), MYSQL.getPassword()));
        jdbc.update("""
                INSERT INTO users (id, login, password, first_name, last_name, register_date, status_id, role_id)
                VALUES (1, 'history', 'unused-test-password', 'History', 'Reader', CURRENT_TIMESTAMP, 1, 2)
                """);
        int quizId = jdbc.queryForObject("SELECT MIN(quiz_id) FROM questions", Integer.class);
        int questionId = jdbc.queryForObject("SELECT MIN(id) FROM questions WHERE quiz_id = ?", Integer.class, quizId);
        int answerId = jdbc.queryForObject("SELECT MIN(id) FROM answers WHERE question_id = ?", Integer.class, questionId);
        String name = jdbc.queryForObject("SELECT name FROM quizzes WHERE id = ?", String.class, quizId);
        jdbc.update("""
                INSERT INTO attempts (id, score, start_time, expires_at, end_time, completed, quiz_id, user_id)
                VALUES (1, 80, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, TRUE, ?, 1),
                       (2, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP + INTERVAL 5 MINUTE, NULL, FALSE, ?, 1)
                """, quizId, quizId);
        jdbc.update("INSERT INTO results (attempt_id, answer_id) VALUES (1, ?)", answerId);
        jdbc.update("""
                INSERT INTO attempt_questions (attempt_id, question_id, question_text, answer_id, answer_text, correct)
                SELECT 2, q.id, q.question, a.id, a.answer, a.correct
                FROM questions q JOIN answers a ON a.question_id = q.id WHERE q.quiz_id = ?
                """, quizId);
        var issued = jdbc.queryForList("SELECT * FROM attempt_questions ORDER BY id");
        jdbc.update("UPDATE questions SET question = 'Edited after issue' WHERE id = ?", questionId);
        jdbc.update("UPDATE answers SET answer = 'Edited option' WHERE id = ?", answerId);

        migration().load().migrate();

        assertThat(jdbc.queryForObject("SELECT archived FROM quizzes WHERE id = ?", Boolean.class, quizId)).isFalse();
        assertThat(jdbc.queryForList("SELECT quiz_name FROM attempts ORDER BY id", String.class))
                .containsExactly(name, name);
        assertThat(jdbc.queryForObject("SELECT score FROM attempts WHERE id = 1", Integer.class)).isEqualTo(80);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM results", Integer.class)).isEqualTo(1);
        assertThat(jdbc.queryForList("SELECT id, attempt_id, question_id, question_text, answer_id, answer_text, correct"
                + " FROM attempt_questions WHERE attempt_id = 2 ORDER BY id")).isEqualTo(issued);
        assertThat(jdbc.queryForObject("SELECT selected FROM attempt_questions WHERE attempt_id = 1 AND answer_id = ?",
                Boolean.class, answerId)).isTrue();
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM attempt_questions"
                + " WHERE attempt_id = 1 AND answer_id <> ? AND selected IS NOT NULL", Integer.class, answerId)).isZero();
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM attempt_questions"
                + " WHERE attempt_id = 2 AND selected IS NOT NULL", Integer.class)).isZero();
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM attempt_questions WHERE attempt_id = 1", Integer.class))
                .isEqualTo(issued.size());
    }

    private static org.flywaydb.core.api.configuration.FluentConfiguration migration() {
        return Flyway.configure().dataSource(MYSQL.getJdbcUrl(), MYSQL.getUsername(), MYSQL.getPassword());
    }
}
