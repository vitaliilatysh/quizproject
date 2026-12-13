package ua.nure.latysh.quizzes.api.quiz;

import jakarta.persistence.LockModeType;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Lock;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

import java.util.List;

public interface AnswerRepository extends JpaRepository<Answer, Integer> {
    List<Answer> findAllByQuestion_IdOrderByIdAsc(Integer questionId);

    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query("SELECT a FROM Answer a WHERE a.question.id = :questionId ORDER BY a.id")
    List<Answer> findAllByQuestionIdForUpdate(@Param("questionId") int questionId);

    @Query("""
            SELECT a FROM Answer a
            WHERE a.question.quiz.id = :quizId
            ORDER BY a.question.id, a.id
            """)
    List<Answer> findAllByQuestionQuizIdOrderByQuestionIdAndId(@Param("quizId") int quizId);

    @Query("""
            SELECT a.question.id AS questionId, a.question.text AS questionText,
                   a.id AS answerId, a.text AS answerText, a.correct AS correct
            FROM Answer a WHERE a.question.quiz.id = :quizId
            ORDER BY a.question.id, a.id
            """)
    List<QuizAttemptSource.Option> findAttemptOptions(@Param("quizId") int quizId);

    @Modifying
    @Query("DELETE FROM Answer a WHERE a.question.id = :questionId")
    void deleteAllByQuestionId(@Param("questionId") int questionId);
}
