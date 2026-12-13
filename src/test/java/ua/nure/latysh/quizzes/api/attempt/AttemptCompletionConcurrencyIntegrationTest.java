package ua.nure.latysh.quizzes.api.attempt;

import org.junit.jupiter.api.Test;
import org.springframework.data.domain.PageRequest;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.jdbc.core.JdbcTemplate;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.mysql.MySQLContainer;
import ua.nure.latysh.quizzes.api.identity.AccountService;
import ua.nure.latysh.quizzes.api.identity.RegisterRequest;
import ua.nure.latysh.quizzes.api.quiz.AnswerRepository;
import ua.nure.latysh.quizzes.api.quiz.QuestionRepository;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminService;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminModels.QuizRequest;
import ua.nure.latysh.quizzes.api.support.ResourceNotFoundException;
import ua.nure.latysh.quizzes.api.result.ResultQueryService;
import ua.nure.latysh.quizzes.api.result.ResultAdminService;
import ua.nure.latysh.quizzes.api.result.ResultSummary;
import ua.nure.latysh.quizzes.api.support.ResourceConflictException;

import java.util.List;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * Proves that the pessimistic row lock ({@code @Lock(PESSIMISTIC_WRITE)}) taken while
 * completing an attempt actually serializes concurrent completions against a real database
 * with real row locking. A MockMvc/H2-backed unit test cannot exercise this: it only ever
 * runs one request at a time.
 */
@Testcontainers
@SpringBootTest(properties = {
        "quiz.security.rate-limit.backend=memory",
        "quiz.security.jwt-secret=cDctaW50ZWdyYXRpb24tc2VjcmV0LW11c3QtYmUtYXQtbGVhc3QtMzItYnl0ZXM=",
        "quiz.security.allowed-origins=https://app.example.test"
})
class AttemptCompletionConcurrencyIntegrationTest {
    @Container
    @ServiceConnection
    private static final MySQLContainer MYSQL = new MySQLContainer("mysql:8.4")
            .withDatabaseName("tests_db")
            .withUsername("quiz")
            .withPassword("quiz-password");

    @Autowired
    private AttemptService attemptService;

    @Autowired
    private AccountService accountService;

    @Autowired
    private JdbcTemplate jdbcTemplate;

    @Autowired
    private QuestionRepository questionRepository;

    @Autowired
    private AnswerRepository answerRepository;

    @Autowired
    private AttemptRepository attemptRepository;

    @Autowired
    private QuizAdminService quizzes;

    @Autowired
    private ResultQueryService resultQueries;

    @Autowired
    private ResultAdminService resultAdmin;

    @Test
    void allowsExactlyOneOfTwoSimultaneousCompletionsToSucceed() throws Exception {
        String username = "concurrentx";
        accountService.register(new RegisterRequest(username, "Concurrent", "Student", "SecretPass1"));

        jdbcTemplate.update("INSERT INTO subjects (name) VALUES ('Concurrency fixture')");
        int subjectId = jdbcTemplate.queryForObject(
                "SELECT id FROM subjects WHERE name = 'Concurrency fixture'", Integer.class);
        jdbcTemplate.update("""
                INSERT INTO quizzes (name, time_to_pass, level_id, subject_id)
                SELECT 'Concurrency fixture', 5, MIN(id), ? FROM levels
                """, subjectId);
        int quizId = jdbcTemplate.queryForObject(
                "SELECT id FROM quizzes WHERE name = 'Concurrency fixture'", Integer.class);
        jdbcTemplate.update(
                "INSERT INTO questions (question, quiz_id) VALUES ('A concurrency question', ?)", quizId);
        int questionId = questionRepository.findAllByQuiz_IdOrderByIdAsc(quizId).get(0).getId();
        jdbcTemplate.update("""
                INSERT INTO answers (answer, correct, question_id) VALUES
                ('Yes', TRUE, ?), ('No', FALSE, ?), ('Maybe', FALSE, ?), ('Later', FALSE, ?)
                """, questionId, questionId, questionId, questionId);
        int answerId = answerRepository.findAllByQuestion_IdOrderByIdAsc(questionId).get(0).getId();
        int attemptId = attemptService.start(quizId, username).attemptId();

        ExecutorService pool = Executors.newFixedThreadPool(2);
        CountDownLatch bothReady = new CountDownLatch(2);
        CountDownLatch go = new CountDownLatch(1);
        Callable<Object> completeAttempt = () -> {
            bothReady.countDown();
            go.await();
            try {
                return attemptService.complete(attemptId, username, Set.of(answerId));
            } catch (ResourceConflictException exception) {
                return exception;
            }
        };

        try {
            Future<Object> first = pool.submit(completeAttempt);
            Future<Object> second = pool.submit(completeAttempt);
            assertThat(bothReady.await(5, TimeUnit.SECONDS)).isTrue();
            go.countDown();

            List<Object> outcomes = List.of(
                    first.get(10, TimeUnit.SECONDS), second.get(10, TimeUnit.SECONDS));

            assertThat(outcomes).filteredOn(AttemptCompletionResponse.class::isInstance).hasSize(1);
            assertThat(outcomes).filteredOn(ResourceConflictException.class::isInstance).hasSize(1);
        } finally {
            pool.shutdown();
        }

        assertThat(attemptRepository.findById(attemptId).orElseThrow().isCompleted()).isTrue();
        assertThat(jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM attempt_questions WHERE attempt_id = ? AND selected = TRUE",
                Integer.class, attemptId)).isEqualTo(1);

        quizzes.updateQuiz(quizId, new QuizRequest("Renamed concurrency fixture", subjectId,
                jdbcTemplate.queryForObject("SELECT level_id FROM quizzes WHERE id = ?", Integer.class, quizId), 5));
        quizzes.deleteQuiz(quizId);
        var page = resultQueries.findCompletedByUsername(username, PageRequest.of(0, 1));
        assertThat(page.getTotalElements()).isEqualTo(1);
        var report = page.getContent().getFirst();
        assertThat(report.attemptId()).isEqualTo(attemptId);
        assertThat(report.quizName()).isEqualTo("Concurrency fixture");
        assertThat(report.score()).isEqualTo(100);
        assertThat(resultQueries.summarizeCompletedByUsername(username)).isEqualTo(new ResultSummary(1, 100.0, 100));
        var administrative = resultAdmin.results(report.completedAt(), report.completedAt(), PageRequest.of(0, 1));
        assertThat(administrative.getTotalElements()).isEqualTo(1);
        assertThat(administrative.getContent()).singleElement().satisfies(row -> {
            assertThat(row.attemptId()).isEqualTo(attemptId);
            assertThat(row.username()).isEqualTo(username);
            assertThat(row.quizName()).isEqualTo("Concurrency fixture");
            assertThat(row.completedAt()).isEqualTo(report.completedAt());
        });
    }

    @Test
    void aConcurrentQuizEditCannotUndoArchiving() throws Exception {
        int subjectId = jdbcTemplate.queryForObject("SELECT MIN(id) FROM subjects", Integer.class);
        int levelId = jdbcTemplate.queryForObject("SELECT MIN(id) FROM levels", Integer.class);
        int quizId = quizzes.createQuiz(new QuizRequest("Archive race", subjectId, levelId, 5)).id();
        CountDownLatch ready = new CountDownLatch(2);
        CountDownLatch go = new CountDownLatch(1);
        try (ExecutorService pool = Executors.newFixedThreadPool(2)) {
            Future<?> edit = pool.submit(() -> {
                ready.countDown();
                go.await();
                try {
                    quizzes.updateQuiz(quizId, new QuizRequest("Edited archive race", subjectId, levelId, 10));
                } catch (ResourceNotFoundException archived) {
                    // The archive obtained the lock first; editing an archive is refused.
                }
                return null;
            });
            Future<?> archive = pool.submit(() -> {
                ready.countDown();
                go.await();
                quizzes.deleteQuiz(quizId);
                return null;
            });
            assertThat(ready.await(5, TimeUnit.SECONDS)).isTrue();
            go.countDown();
            edit.get(10, TimeUnit.SECONDS);
            archive.get(10, TimeUnit.SECONDS);
        }
        assertThat(jdbcTemplate.queryForObject(
                "SELECT archived FROM quizzes WHERE id = ?", Boolean.class, quizId)).isTrue();
    }

}
