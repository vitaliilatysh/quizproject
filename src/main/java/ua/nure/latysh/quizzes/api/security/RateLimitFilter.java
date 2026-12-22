package ua.nure.latysh.quizzes.api.security;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import io.micrometer.core.instrument.MeterRegistry;
import org.springframework.dao.DataAccessException;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.cors.CorsUtils;
import org.springframework.web.filter.OncePerRequestFilter;
import ua.nure.latysh.quizzes.api.config.SecurityProperties;

import java.io.IOException;
import java.util.Set;

@Component
public class RateLimitFilter extends OncePerRequestFilter {
    static final String METRIC = "quiz.rate.limit.requests";
    static final String EXCEEDED_MESSAGE = "Rate limit exceeded";
    static final String UNAVAILABLE_MESSAGE = "Rate limiting is temporarily unavailable";

    /**
     * The endpoints that verify a password, and so share the password budget of their address.
     *
     * <p>Membership is decided by what the endpoint does with a password, not
     * by where it sits in the URL tree: {@code /users/me/password} is not under
     * {@code /auth}, but it hands {@code currentPassword} to the same encoder
     * {@code /auth/login} does, and a wrong one fails it the same way. Left in
     * the general bucket it allowed {@code requests} guesses a minute at a
     * password that is very often reusable elsewhere.
     * A caller needs a valid access token to reach it, so this is the borrowed
     * session and the stolen token, not the anonymous crawler; those are
     * exactly the cases where the password is the thing still worth protecting.
     *
     * <p>This budget is per address, and one address can be a whole class. The
     * tighter one, per account, is {@link AccountRateLimiter}'s: the account is
     * in the body, which this filter does not read.
     *
     * <p>Versioned endpoint paths are part of the public API contract and must
     * stay aligned with the controller mappings, not vary by deployment.
     */
    @SuppressWarnings("java:S1075")
    private static final Set<String> PASSWORD_PATHS = Set.of(
            "/api/v1/auth/login",
            "/api/v1/auth/register",
            "/api/v1/users/me/password");

    private final RateLimitService rateLimitService;
    private final ClientIpResolver clientIpResolver;
    private final ApiErrorWriter errorWriter;
    private final SecurityProperties properties;
    private final MeterRegistry meterRegistry;

    public RateLimitFilter(
            RateLimitService rateLimitService,
            ClientIpResolver clientIpResolver,
            ApiErrorWriter errorWriter,
            SecurityProperties properties,
            MeterRegistry meterRegistry) {
        this.rateLimitService = rateLimitService;
        this.clientIpResolver = clientIpResolver;
        this.errorWriter = errorWriter;
        this.properties = properties;
        this.meterRegistry = meterRegistry;
    }

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        return !request.getRequestURI().startsWith("/api/") || CorsUtils.isPreFlightRequest(request);
    }

    @Override
    protected void doFilterInternal(
            HttpServletRequest request,
            HttpServletResponse response,
            FilterChain filterChain) throws ServletException, IOException {
        boolean sensitiveAuthentication = PASSWORD_PATHS.contains(request.getRequestURI());
        int limit = sensitiveAuthentication
                ? properties.rateLimit().clientLoginAttempts()
                : properties.rateLimit().requests();
        String scope = sensitiveAuthentication ? "auth" : "api";
        String key = scope + ":" + clientIpResolver.resolve(request);
        RateLimitDecision decision;
        try {
            decision = rateLimitService.acquire(key, limit, properties.rateLimit().window());
        } catch (DataAccessException _) {
            recordMetric(scope, "unavailable");
            errorWriter.write(request, response, HttpStatus.SERVICE_UNAVAILABLE,
                    UNAVAILABLE_MESSAGE);
            return;
        }

        decision.writeHeaders(response);
        if (!decision.allowed()) {
            recordMetric(scope, "blocked");
            errorWriter.write(request, response, HttpStatus.TOO_MANY_REQUESTS, EXCEEDED_MESSAGE);
            return;
        }
        recordMetric(scope, "allowed");
        filterChain.doFilter(request, response);
    }

    private void recordMetric(String scope, String outcome) {
        meterRegistry.counter(METRIC, "scope", scope, "outcome", outcome).increment();
    }
}
