package ua.nure.latysh.quizzes.api.quiz;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.mysql.MySQLContainer;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminModels.AnswerRequest;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminModels.AnswerResponse;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminModels.QuestionRequest;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminModels.QuestionResponse;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminModels.QuizRequest;
import ua.nure.latysh.quizzes.api.support.ResourceNotFoundException;

import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.function.Function;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** Real MySQL transactions must serialize complete content changes with archiving. */
@Testcontainers
@SpringBootTest(properties = {
        "quiz.security.rate-limit.backend=memory",
        "quiz.security.jwt-secret=cXVpei1jb250ZW50LWNvbmN1cnJlbmN5LXNlY3JldC0zMi1ieXRlcyE=",
        "quiz.security.allowed-origins=https://app.example.test"
})
class QuestionConcurrencyIntegrationTest {
    @Container
    @ServiceConnection
    private static final MySQLContainer MYSQL = new MySQLContainer("mysql:8.4")
            .withDatabaseName("tests_db")
            .withUsername("quiz")
            .withPassword("quiz-password")
            .withCommand("--innodb-lock-wait-timeout=10");

    @Autowired
    private QuizAdminService quizzes;

    @Autowired
    private QuestionAdminService questions;

    @Autowired
    private JdbcTemplate jdbc;

    @Autowired
    private PlatformTransactionManager transactions;

    @Test
    void theSecondEditReplacesTheWholeQuestionAfterTheFirstCommit() throws Exception {
        Fixture fixture = fixture("Concurrent question edits");
        QuestionRequest first = request("First question", "First answer", "Two");
        // These fields match the ORIGINAL database values. An unlocked stale
        // entity sees no changes to them, so dirty checking would leave the
        // first writer's question text and first answer beside our second answer.
        QuestionRequest second = request("Original question", "One", "Second answer");
        try (ExecutorService worker = Executors.newSingleThreadExecutor()) {
            Future<Object> pending = transaction().execute(status -> {
                questions.updateQuestion(fixture.questionId(), first);
                return behindLock(worker, () -> questions.updateQuestion(fixture.questionId(), second));
            });
            QuestionResponse result = (QuestionResponse) pending.get(20, TimeUnit.SECONDS);
            assertThat(result.text()).isEqualTo(second.text());
            assertThat(result.answers()).extracting(AnswerResponse::text)
                    .containsExactly("One", "Second answer", "Three", "Four");
            assertThat(questions.questions(fixture.quizId())).containsExactly(result);
        }
    }

    @Test
    void creatingAQuestionAfterAnArchiveCommitIsRefused() throws Exception {
        refusesAfterArchive("Archive before create", fixture ->
                questions.createQuestion(fixture.quizId(), request("Late question", "One", "Two")));
    }

    @Test
    void editingAQuestionAfterAnArchiveCommitIsRefused() throws Exception {
        refusesAfterArchive("Archive before edit", fixture ->
                questions.updateQuestion(fixture.questionId(), request("Late edit", "Changed", "Two")));
    }

    @Test
    void deletingAQuestionAfterAnArchiveCommitIsRefused() throws Exception {
        refusesAfterArchive("Archive before delete", fixture -> {
            questions.deleteQuestion(fixture.questionId());
            return null;
        });
    }

    @Test
    void deletingBeforeEditingMakesTheWaitingEditNotFound() throws Exception {
        Fixture fixture = fixture("Delete before edit");
        try (ExecutorService worker = Executors.newSingleThreadExecutor()) {
            Future<Object> pending = transaction().execute(status -> {
                questions.deleteQuestion(fixture.questionId());
                return behindLock(worker, () -> questions.updateQuestion(fixture.questionId(),
                        request("Late edit", "Changed", "Two")));
            });
            assertThat(pending.get(20, TimeUnit.SECONDS)).isInstanceOf(ResourceNotFoundException.class);
            assertThat(questions.questions(fixture.quizId())).isEmpty();
        }
    }

    @Test
    void anEditThatObtainsTheLockFirstCommitsBeforeArchiving() throws Exception {
        Fixture fixture = fixture("Edit before archive");
        try (ExecutorService worker = Executors.newSingleThreadExecutor()) {
            Future<Object> pending = transaction().execute(status -> {
                questions.updateQuestion(fixture.questionId(), request("Allowed edit", "Changed", "Two"));
                return behindLock(worker, () -> {
                    quizzes.deleteQuiz(fixture.quizId());
                    return null;
                });
            });
            assertThat(pending.get(20, TimeUnit.SECONDS)).isNull();
            assertThat(jdbc.queryForObject("SELECT archived FROM quizzes WHERE id = ?",
                    Boolean.class, fixture.quizId())).isTrue();
            assertThat(jdbc.queryForObject("SELECT question FROM questions WHERE id = ?",
                    String.class, fixture.questionId())).isEqualTo("Allowed edit");
        }
    }

    private void refusesAfterArchive(String name, Function<Fixture, Object> mutation) throws Exception {
        Fixture fixture = fixture(name);
        try (ExecutorService worker = Executors.newSingleThreadExecutor()) {
            Future<Object> pending = transaction().execute(status -> {
                quizzes.deleteQuiz(fixture.quizId());
                return behindLock(worker, () -> mutation.apply(fixture));
            });
            assertThat(pending.get(20, TimeUnit.SECONDS)).isInstanceOf(ResourceNotFoundException.class);
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM questions WHERE quiz_id = ?",
                    Integer.class, fixture.quizId())).isEqualTo(1);
            assertThat(jdbc.queryForObject("SELECT question FROM questions WHERE id = ?",
                    String.class, fixture.questionId())).isEqualTo("Original question");
            assertThat(jdbc.queryForList("SELECT answer FROM answers WHERE question_id = ? ORDER BY id",
                    String.class, fixture.questionId())).containsExactly("One", "Two", "Three", "Four");
        }
    }

    private static Future<Object> behindLock(ExecutorService worker, Callable<?> operation) {
        CountDownLatch started = new CountDownLatch(1);
        Future<Object> result = worker.submit(() -> {
            started.countDown();
            try {
                return operation.call();
            } catch (ResourceNotFoundException missing) {
                return missing;
            }
        });
        try {
            assertThat(started.await(5, TimeUnit.SECONDS)).as("the second transaction started").isTrue();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new AssertionError(interrupted);
        }
        assertThatThrownBy(() -> result.get(250, TimeUnit.MILLISECONDS))
                .as("the second operation must wait until the first transaction commits")
                .isInstanceOf(TimeoutException.class);
        return result;
    }

    private TransactionTemplate transaction() {
        var transaction = new TransactionTemplate(transactions);
        transaction.setIsolationLevel(TransactionDefinition.ISOLATION_REPEATABLE_READ);
        return transaction;
    }

    private Fixture fixture(String name) {
        int subject = jdbc.queryForObject("SELECT MIN(id) FROM subjects", Integer.class);
        int level = jdbc.queryForObject("SELECT MIN(id) FROM levels", Integer.class);
        int quiz = quizzes.createQuiz(new QuizRequest(name, subject, level, 5)).id();
        int question = questions.createQuestion(quiz, request("Original question", "One", "Two")).id();
        return new Fixture(quiz, question);
    }

    private static QuestionRequest request(String text, String first, String second) {
        return new QuestionRequest(text, List.of(new AnswerRequest(first, true),
                new AnswerRequest(second, false), new AnswerRequest("Three", false), new AnswerRequest("Four", false)));
    }

    private record Fixture(int quizId, int questionId) {
    }
}
