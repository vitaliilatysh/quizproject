package ua.nure.latysh.quizzes.api.security;

import jakarta.servlet.http.HttpServletResponse;
import org.springframework.http.HttpHeaders;

public record RateLimitDecision(boolean allowed, int limit, int remaining, long retryAfterSeconds) {
    void writeHeaders(HttpServletResponse response) {
        response.setHeader("X-RateLimit-Limit", Integer.toString(limit));
        response.setHeader("X-RateLimit-Remaining", Integer.toString(remaining));
        if (!allowed) {
            response.setHeader(HttpHeaders.RETRY_AFTER, Long.toString(retryAfterSeconds));
        }
    }
}
