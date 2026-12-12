package ua.nure.latysh.quizzes.api.attempt;

import org.springframework.stereotype.Component;
import ua.nure.latysh.quizzes.api.quiz.Quiz;
import ua.nure.latysh.quizzes.api.quiz.QuizAttemptSource;
import ua.nure.latysh.quizzes.api.identity.UserLookup;
import ua.nure.latysh.quizzes.api.observability.QuizMetrics;
import ua.nure.latysh.quizzes.api.support.ResourceNotFoundException;

import java.time.Clock;
import java.time.Instant;
import java.time.temporal.ChronoUnit;

/** Starts an attempt only after the user and quiz have passed their guards. */
@Component
final class AttemptStarter {
    private final QuizAttemptSource catalogue;
    private final UserLookup users;
    private final AttemptRepository attemptRepository;
    private final AttemptSnapshotStore snapshots;
    private final Clock clock;
    private final QuizMetrics metrics;

    AttemptStarter(
            QuizAttemptSource catalogue,
            UserLookup users,
            AttemptRepository attemptRepository,
            AttemptSnapshotStore snapshots,
            Clock clock,
            QuizMetrics metrics) {
        this.catalogue = catalogue;
        this.users = users;
        this.attemptRepository = attemptRepository;
        this.snapshots = snapshots;
        this.clock = clock;
        this.metrics = metrics;
    }

    AttemptResponse start(int quizId, String username) {
        Quiz quiz = catalogue.requireReadyQuiz(quizId);
        var user = users.findByLogin(username)
                .orElseThrow(() -> new ResourceNotFoundException("Current user was not found"));
        Instant startedAt = clock.instant();
        Instant expiresAt = startedAt.plus(quiz.getTimeToPass(), ChronoUnit.MINUTES);
        var attempt = new Attempt(startedAt, expiresAt, quiz, user);
        attemptRepository.saveAndFlush(attempt);

        // Persist first and build the response from those same rows: what the
        // reader receives is exactly what completion will later score.
        AttemptResponse response = snapshots.toResponse(attempt, snapshots.create(attempt));
        metrics.recordStartedAttempt();
        return response;
    }
}
