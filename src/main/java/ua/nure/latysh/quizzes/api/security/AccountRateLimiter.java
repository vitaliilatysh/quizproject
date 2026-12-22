package ua.nure.latysh.quizzes.api.security;

import io.micrometer.core.instrument.MeterRegistry;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.dao.DataAccessException;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import ua.nure.latysh.quizzes.api.config.SecurityProperties;

/**
 * The strict budget for guessing one account's password from one address.
 *
 * <p>{@link RateLimitFilter} has already charged the address by the time this
 * runs. That budget is wide enough for a class signing in behind one router,
 * so on its own it would also allow that many guesses at a single password.
 *
 * <p>The address stays in the key on purpose. A budget per account alone would
 * let anyone lock somebody else out by spending it for them.
 */
@Component
public class AccountRateLimiter {
    private static final String SCOPE = "account";

    private final RateLimitService rateLimitService;
    private final ClientIpResolver clientIpResolver;
    private final SecurityProperties properties;
    private final MeterRegistry meterRegistry;

    public AccountRateLimiter(
            RateLimitService rateLimitService,
            ClientIpResolver clientIpResolver,
            SecurityProperties properties,
            MeterRegistry meterRegistry) {
        this.rateLimitService = rateLimitService;
        this.clientIpResolver = clientIpResolver;
        this.properties = properties;
        this.meterRegistry = meterRegistry;
    }

    /**
     * Spends one attempt, and replaces the address's rate-limit headers with
     * this tighter budget's: it is the one the caller will run out of first.
     */
    public void acquire(String account, HttpServletRequest request, HttpServletResponse response) {
        String key = SCOPE + ":" + clientIpResolver.resolve(request) + ":" + account;
        RateLimitDecision decision;
        try {
            decision = rateLimitService.acquire(
                    key, properties.rateLimit().loginAttempts(), properties.rateLimit().window());
        } catch (DataAccessException exception) {
            recordMetric("unavailable");
            throw new RateLimitException(HttpStatus.SERVICE_UNAVAILABLE,
                    RateLimitFilter.UNAVAILABLE_MESSAGE, exception);
        }
        decision.writeHeaders(response);
        if (!decision.allowed()) {
            recordMetric("blocked");
            throw new RateLimitException(HttpStatus.TOO_MANY_REQUESTS, RateLimitFilter.EXCEEDED_MESSAGE);
        }
        recordMetric("allowed");
    }

    private void recordMetric(String outcome) {
        meterRegistry.counter(RateLimitFilter.METRIC, "scope", SCOPE, "outcome", outcome).increment();
    }
}
