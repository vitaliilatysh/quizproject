package ua.nure.latysh.quizzes.api;

import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.mysql.MySQLContainer;

import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

@Testcontainers
class DemoContentMigrationIntegrationTest {
    @Container
    private static final MySQLContainer MYSQL = new MySQLContainer("mysql:8.4")
            .withDatabaseName("tests_db")
            .withUsername("quiz")
            .withPassword("quiz-password");

    private JdbcTemplate jdbc;

    @BeforeEach
    void createTheSchemaAsItStoodBeforeTheContentUpdate() {
        var previous = migration().target("6").cleanDisabled(false).load();
        previous.clean();
        previous.migrate();
        jdbc = new JdbcTemplate(new DriverManagerDataSource(
                MYSQL.getJdbcUrl(), MYSQL.getUsername(), MYSQL.getPassword()));
    }

    @Test
    void updatesBothUntouchedExamplesWithoutChangingAnswerIdentitiesOrAttemptHistory() {
        jdbc.update("""
                INSERT INTO users (id, login, password, first_name, last_name, register_date, status_id, role_id)
                VALUES (1, 'reader', 'unused-test-password', 'Test', 'Reader', CURRENT_TIMESTAMP, 1, 2)
                """);
        jdbc.update("""
                INSERT INTO attempts (id, start_time, expires_at, quiz_id, user_id)
                VALUES (1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP + INTERVAL 5 MINUTE, 1, 1)
                """);
        jdbc.update("""
                INSERT INTO attempt_questions
                    (attempt_id, question_id, question_text, answer_id, answer_text, correct)
                SELECT 1, q.id, q.question, a.id, a.answer, a.correct
                FROM questions q JOIN answers a ON a.question_id = q.id WHERE q.quiz_id = 1
                """);
        var snapshot = jdbc.queryForList("SELECT * FROM attempt_questions ORDER BY id");
        var answers = jdbc.queryForList("SELECT id, question_id, correct FROM answers ORDER BY id");

        migration().load().migrate();

        assertThat(jdbc.queryForList("SELECT name FROM quizzes ORDER BY id", String.class))
                .containsExactly("Java: основи мови", "Java: масиви", "Test3", "Test4");
        assertThat(jdbc.queryForObject("SELECT subject_id FROM quizzes WHERE id = 2", Integer.class)).isEqualTo(2);
        assertThat(jdbc.queryForObject("SELECT question FROM questions WHERE id = 1", String.class))
                .isEqualTo("Які з наведених типів є примітивними в Java?");
        assertThat(jdbc.queryForObject("SELECT answer FROM answers WHERE id = 2", String.class)).isEqualTo("String");
        assertThat(jdbc.queryForList("SELECT id, question_id, correct FROM answers ORDER BY id")).isEqualTo(answers);
        assertThat(jdbc.queryForList("SELECT * FROM attempt_questions ORDER BY id")).isEqualTo(snapshot);
        assertThat(migration().load().migrate().migrationsExecuted).isZero();
    }

    @ParameterizedTest
    @ValueSource(strings = {
            "UPDATE quizzes SET name = 'Edited Java' WHERE id = 1",
            "UPDATE quizzes SET name = 'test1' WHERE id = 1",
            "UPDATE quizzes SET time_to_pass = 7 WHERE id = 1",
            "UPDATE quizzes SET level_id = 2 WHERE id = 1",
            "UPDATE quizzes SET subject_id = 3 WHERE id = 1",
            "UPDATE questions SET question = 'My question' WHERE id = 1",
            "UPDATE questions SET question = 'question1' WHERE id = 1",
            "UPDATE answers SET answer = 'My answer' WHERE id = 1",
            "UPDATE answers SET answer = 'Correct' WHERE id = 1",
            "UPDATE answers SET correct = FALSE WHERE id = 1",
            "INSERT INTO questions (question, quiz_id) VALUES ('Extra question', 1)",
            "INSERT INTO answers (answer, correct, question_id) VALUES ('Extra answer', TRUE, 1)",
            "DELETE FROM answers WHERE id = 1",
            "INSERT INTO quizzes (name, time_to_pass, level_id, subject_id) VALUES ('Java: основи мови', 5, 1, 1)"
    })
    void preservesTheWholeEditedQuizAndStillUpdatesTheOtherExample(String edit) {
        jdbc.update(edit);
        var edited = quizState(1);

        migration().load().migrate();

        assertThat(quizState(1)).isEqualTo(edited);
        assertThat(jdbc.queryForObject("SELECT name FROM quizzes WHERE id = 2", String.class))
                .isEqualTo("Java: масиви");
    }

    @Test
    void keepsTheArrayExampleWhenItsTargetSubjectHasBeenRepurposed() {
        jdbc.update("UPDATE subjects SET name = 'Custom subject' WHERE id = 2");
        var edited = quizState(2);

        migration().load().migrate();

        assertThat(quizState(2)).isEqualTo(edited);
        assertThat(jdbc.queryForObject("SELECT name FROM quizzes WHERE id = 1", String.class))
                .isEqualTo("Java: основи мови");
    }

    private List<Map<String, Object>> quizState(int id) {
        return jdbc.queryForList("""
                SELECT quiz.*, question.id AS question_id, question.question,
                       answer.id AS answer_id, answer.answer, answer.correct
                FROM quizzes quiz
                LEFT JOIN questions question ON question.quiz_id = quiz.id
                LEFT JOIN answers answer ON answer.question_id = question.id
                WHERE quiz.id = ? ORDER BY question.id, answer.id
                """, id);
    }

    private static org.flywaydb.core.api.configuration.FluentConfiguration migration() {
        return Flyway.configure().dataSource(MYSQL.getJdbcUrl(), MYSQL.getUsername(), MYSQL.getPassword())
                .target("7");
    }
}
