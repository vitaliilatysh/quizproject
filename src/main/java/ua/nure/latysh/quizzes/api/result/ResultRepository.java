package ua.nure.latysh.quizzes.api.result;

import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.Repository;
import org.springframework.data.repository.query.Param;
import ua.nure.latysh.quizzes.api.attempt.Attempt;

import java.time.Instant;

/** Read-only reporting queries over completed attempts; exposes no attempt writes. */
interface ResultRepository extends Repository<Attempt, Integer> {
    String COMPLETED_ATTEMPTS = """
            SELECT a.id AS attemptId, a.user.login AS username, a.quiz.id AS quizId,
                   COALESCE(a.quizName, a.quiz.name) AS quizName,
                   a.score AS score, a.endTime AS completedAt
            FROM Attempt a
            WHERE a.completed = true AND a.endTime IS NOT NULL
            """;

    @Query(value = COMPLETED_ATTEMPTS + """
            AND a.user.login = :username
            ORDER BY a.endTime DESC, a.id DESC
            """, countQuery = """
            SELECT COUNT(a) FROM Attempt a
            WHERE a.user.login = :username AND a.completed = true AND a.endTime IS NOT NULL
            """)
    Page<CompletedAttempt> findCompletedByUsername(@Param("username") String username, Pageable pageable);

    @Query("""
            SELECT new ua.nure.latysh.quizzes.api.result.ResultSummary(
                COUNT(a), COALESCE(AVG(a.score), 0.0), COALESCE(MAX(a.score), 0))
            FROM Attempt a
            WHERE a.user.login = :username AND a.completed = true AND a.endTime IS NOT NULL
            """)
    ResultSummary summarizeCompletedByUsername(@Param("username") String username);

    @Query(value = COMPLETED_ATTEMPTS + """
            AND (:from IS NULL OR a.endTime >= :from)
            AND (:to IS NULL OR a.endTime <= :to)
            ORDER BY a.endTime DESC, a.id DESC
            """, countQuery = """
            SELECT COUNT(a) FROM Attempt a
            WHERE a.completed = true AND a.endTime IS NOT NULL
              AND (:from IS NULL OR a.endTime >= :from)
              AND (:to IS NULL OR a.endTime <= :to)
            """)
    Page<CompletedAttempt> findCompletedInRange(
            @Param("from") Instant from, @Param("to") Instant to, Pageable pageable);

    interface CompletedAttempt {
        int getAttemptId();
        String getUsername();
        int getQuizId();
        String getQuizName();
        int getScore();
        Instant getCompletedAt();
    }
}
