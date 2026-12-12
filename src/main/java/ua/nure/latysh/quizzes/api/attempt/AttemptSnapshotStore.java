package ua.nure.latysh.quizzes.api.attempt;

import org.springframework.stereotype.Component;
import ua.nure.latysh.quizzes.api.quiz.QuizAttemptSource;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Set;

/** Stores and projects the immutable quiz definition issued with an attempt. */
@Component
final class AttemptSnapshotStore {
    private final AttemptQuestionRepository attemptQuestionRepository;
    private final QuizAttemptSource catalogue;

    AttemptSnapshotStore(
            AttemptQuestionRepository attemptQuestionRepository,
            QuizAttemptSource catalogue) {
        this.attemptQuestionRepository = attemptQuestionRepository;
        this.catalogue = catalogue;
    }

    List<AttemptQuestion> create(Attempt attempt) {
        return attemptQuestionRepository.saveAll(copyOfQuiz(attempt, attempt.getQuiz().getId()));
    }

    /**
     * Returns the snapshot this attempt was issued with.
     *
     * <p>The live-quiz fallback covers rolling deployments from before snapshot
     * rows existed. Every new attempt receives stored rows through
     * {@link #create(Attempt)}.
     */
    List<AttemptQuestion> find(Attempt attempt) {
        List<AttemptQuestion> stored =
                attemptQuestionRepository.findAllByAttempt_IdOrderByQuestionIdAscAnswerIdAsc(attempt.getId());
        return stored.isEmpty() ? copyOfQuiz(attempt, attempt.getQuiz().getId()) : stored;
    }

    void recordSelection(List<AttemptQuestion> snapshot, Set<Integer> answerIds) {
        snapshot.forEach(option -> option.recordSelection(answerIds.contains(option.getAnswerId())));
        // Also persists the compatibility fallback when an older writer created no snapshot.
        attemptQuestionRepository.saveAll(snapshot);
    }

    AttemptResponse toResponse(Attempt attempt, List<AttemptQuestion> snapshot) {
        return new AttemptResponse(
                attempt.getId(),
                attempt.getQuiz().getId(),
                attempt.getStartTime(),
                attempt.getExpiresAt(),
                attempt.isCompleted(),
                attempt.isCompleted() ? attempt.getScore() : null,
                attempt.getEndTime(),
                questionsOf(snapshot));
    }

    private List<AttemptQuestion> copyOfQuiz(Attempt attempt, int quizId) {
        return catalogue.options(quizId).stream()
                .map(option -> new AttemptQuestion(attempt, option.getQuestionId(), option.getQuestionText(),
                        option.getAnswerId(), option.getAnswerText(), option.getCorrect()))
                .toList();
    }

    private static List<AttemptQuestionResponse> questionsOf(List<AttemptQuestion> snapshot) {
        var questions = new LinkedHashMap<Integer, MutableQuestion>();
        for (AttemptQuestion option : snapshot) {
            questions
                    .computeIfAbsent(option.getQuestionId(), ignored -> new MutableQuestion(option.getQuestionText()))
                    .answers()
                    .add(new AnswerOptionResponse(option.getAnswerId(), option.getAnswerText()));
        }
        return questions.entrySet().stream()
                .map(entry -> new AttemptQuestionResponse(
                        entry.getKey(), entry.getValue().text(), List.copyOf(entry.getValue().answers())))
                .toList();
    }

    private record MutableQuestion(String text, List<AnswerOptionResponse> answers) {
        private MutableQuestion(String text) {
            this(text, new ArrayList<>());
        }
    }
}
