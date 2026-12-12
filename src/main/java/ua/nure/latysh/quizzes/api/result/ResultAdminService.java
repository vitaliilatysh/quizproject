package ua.nure.latysh.quizzes.api.result;

import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import ua.nure.latysh.quizzes.api.result.ResultAdminModels.ResultResponse;
import ua.nure.latysh.quizzes.api.support.InvalidRequestException;

import java.time.Instant;

/**
 * Completed attempts across every reader, for reporting.
 *
 * <p>Reads only, and one aggregate, which is why it is its own service rather
 * than a method on one of the others: nothing here administers anything. See
 * the package documentation for transactions.
 */
@Service
@Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
public class ResultAdminService {
    private final ResultRepository results;

    public ResultAdminService(ResultRepository results) {
        this.results = results;
    }

    public Page<ResultResponse> results(Instant from, Instant to, Pageable pageable) {
        if (from != null && to != null && from.isAfter(to)) {
            throw new InvalidRequestException("Result range start must not be after its end");
        }
        return results.findCompletedInRange(from, to, pageable)
                .map(attempt -> new ResultResponse(
                        attempt.getAttemptId(),
                        attempt.getUsername(),
                        attempt.getQuizId(),
                        attempt.getQuizName(),
                        attempt.getScore(),
                        attempt.getCompletedAt()));
    }
}
