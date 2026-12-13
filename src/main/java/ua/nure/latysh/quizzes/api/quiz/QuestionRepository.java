package ua.nure.latysh.quizzes.api.quiz;

import jakarta.persistence.LockModeType;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Lock;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

import java.util.Collection;
import java.util.List;
import java.util.Optional;

public interface QuestionRepository extends JpaRepository<Question, Integer> {
    List<Question> findAllByQuiz_IdOrderByIdAsc(Integer quizId);

    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query("SELECT q FROM Question q WHERE q.id = :questionId")
    Optional<Question> findByIdForUpdate(@Param("questionId") int questionId);

    long countByQuiz_Id(Integer quizId);

    @Query("""
            SELECT q.quiz.id AS quizId, COUNT(q) AS total
            FROM Question q
            WHERE q.quiz.id IN :quizIds
            GROUP BY q.quiz.id
            """)
    List<QuizQuestionCount> countAllGroupedByQuizIds(@Param("quizIds") Collection<Integer> quizIds);

    @Query("""
            SELECT COUNT(q)
            FROM Question q
            WHERE q.quiz.id = :quizId
              AND (
                (SELECT COUNT(a) FROM Answer a WHERE a.question = q) <> 4
                OR (SELECT COUNT(a) FROM Answer a WHERE a.question = q AND a.correct = true) = 0
              )
            """)
    long countInvalidQuestions(@Param("quizId") int quizId);

    interface QuizQuestionCount {
        Integer getQuizId();

        long getTotal();
    }
}
