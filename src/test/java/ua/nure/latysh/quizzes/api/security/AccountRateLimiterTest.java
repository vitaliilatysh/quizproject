package ua.nure.latysh.quizzes.api.security;

import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.http.HttpStatus;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import ua.nure.latysh.quizzes.api.config.SecurityProperties;
import ua.nure.latysh.quizzes.api.config.SecurityProperties.RateLimitProperties;

import java.time.Duration;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static ua.nure.latysh.quizzes.api.config.SecurityProperties.RateLimitProperties.Backend.REDIS;

class AccountRateLimiterTest {
    @Test
    void refusesThePasswordCheckWhenTheCounterIsUnavailable() {
        RateLimitService service = mock(RateLimitService.class);
        ClientIpResolver resolver = mock(ClientIpResolver.class);
        var registry = new SimpleMeterRegistry();
        var limiter = new AccountRateLimiter(service, resolver, properties(limits(5, 40)), registry);
        var request = new MockHttpServletRequest("POST", "/api/v1/auth/login");
        var response = new MockHttpServletResponse();
        when(resolver.resolve(request)).thenReturn("203.0.113.7");
        when(service.acquire("account:203.0.113.7:olena", 5, Duration.ofMinutes(1)))
                .thenThrow(new DataAccessResourceFailureException("Redis is unavailable"));

        var refusal = assertThrows(RateLimitException.class,
                () -> limiter.acquire("olena", request, response));

        assertEquals(HttpStatus.SERVICE_UNAVAILABLE, refusal.status());
        assertEquals("Rate limiting is temporarily unavailable", refusal.getMessage());
        assertEquals(1.0, registry.get("quiz.rate.limit.requests")
                .tags("scope", "account", "outcome", "unavailable").counter().count());
    }

    @Test
    void anAddressNeverGetsLessThanOneAccount() {
        assertEquals(40, limits(5, 40).clientLoginAttempts());
        assertEquals(100, limits(100, 40).clientLoginAttempts());
    }

    private static RateLimitProperties limits(int perAccount, int perClient) {
        return new RateLimitProperties(REDIS, 120, perAccount, perClient, Duration.ofMinutes(1), 100, List.of());
    }

    private static SecurityProperties properties(RateLimitProperties limits) {
        return new SecurityProperties("secret", "issuer", Duration.ofMinutes(15), Duration.ofDays(7),
                List.of("https://example.test"), limits);
    }
}
