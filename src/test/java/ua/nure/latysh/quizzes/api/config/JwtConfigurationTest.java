package ua.nure.latysh.quizzes.api.config;

import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.util.List;

import static ua.nure.latysh.quizzes.api.config.SecurityProperties.RateLimitProperties.Backend.MEMORY;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class JwtConfigurationTest {
    private final JwtConfiguration configuration = new JwtConfiguration();

    @Test
    void createsA256BitOrStrongerHmacKey() {
        var key = configuration.jwtSecretKey(properties(
                "cDctdGVzdC1zZWNyZXQtbXVzdC1iZS1hdC1sZWFzdC0zMi1ieXRlcw=="));

        assertEquals("HmacSHA256", key.getAlgorithm());
        assertEquals(40, key.getEncoded().length);
    }

    @Test
    void rejectsMalformedAndShortSecrets() {
        SecurityProperties malformed = properties("not-base64!");
        SecurityProperties tooShort = properties("c2hvcnQ=");

        assertThrows(IllegalStateException.class,
                () -> configuration.jwtSecretKey(malformed));
        assertThrows(IllegalStateException.class,
                () -> configuration.jwtSecretKey(tooShort));
    }

    private static SecurityProperties properties(String secret) {
        return new SecurityProperties(secret, "quiz-api", Duration.ofMinutes(15), Duration.ofDays(7),
                List.of("https://example.test"),
                new SecurityProperties.RateLimitProperties(
                        MEMORY, 100, 3, 40, Duration.ofMinutes(1), 100, List.of("127.0.0.1/32")));
    }
}
