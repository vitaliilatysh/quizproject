package ua.nure.latysh.quizzes.api.quiz;

import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import ua.nure.latysh.quizzes.api.support.ResourceConflictException;
import ua.nure.latysh.quizzes.api.support.ResourceNotFoundException;

import java.util.List;

/** Catalogue rules and option data needed to issue an attempt. */
@Service
@Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
public class QuizAttemptSource {
    private final QuizRepository quizzes;
    private final QuestionRepository questions;
    private final AnswerRepository answers;

    public QuizAttemptSource(QuizRepository quizzes, QuestionRepository questions, AnswerRepository answers) {
        this.quizzes = quizzes;
        this.questions = questions;
        this.answers = answers;
    }

    public Quiz requireReadyQuiz(int quizId) {
        Quiz quiz = quizzes.findById(quizId)
                .filter(value -> !value.isArchived())
                .orElseThrow(() -> new ResourceNotFoundException("Quiz " + quizId + " was not found"));
        long invalidQuestions = questions.countInvalidQuestions(quizId);
        long totalQuestions = questions.countByQuiz_Id(quizId);
        if (totalQuestions == 0 || invalidQuestions > 0) {
            throw new ResourceConflictException("Quiz " + quizId + " is not ready for attempts");
        }
        return quiz;
    }

    public List<Option> options(int quizId) {
        return answers.findAttemptOptions(quizId);
    }

    /** Scalar projection: no question or answer entities cross the feature boundary. */
    public interface Option {
        int getQuestionId();
        String getQuestionText();
        int getAnswerId();
        String getAnswerText();
        boolean getCorrect();
    }
}
