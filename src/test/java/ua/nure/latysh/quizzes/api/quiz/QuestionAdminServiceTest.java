package ua.nure.latysh.quizzes.api.quiz;

import org.junit.jupiter.api.Test;
import ua.nure.latysh.quizzes.api.support.ResourceNotFoundException;

import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class QuestionAdminServiceTest {
    @Test
    void aQuestionDeletedBeforeTheCurrentReadIsNotFound() {
        var quizzes = mock(QuizRepository.class);
        var questions = mock(QuestionRepository.class);
        var answers = mock(AnswerRepository.class);
        when(quizzes.findByQuestionIdForUpdate(7)).thenReturn(Optional.of(new Quiz()));
        when(questions.findByIdForUpdate(7)).thenReturn(Optional.empty());

        var service = new QuestionAdminService(questions, answers, quizzes);

        assertThatThrownBy(() -> service.deleteQuestion(7))
                .isInstanceOf(ResourceNotFoundException.class)
                .hasMessage("Question 7 was not found");
        verifyNoInteractions(answers);
    }
}
