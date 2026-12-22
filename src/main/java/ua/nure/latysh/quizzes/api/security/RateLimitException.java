package ua.nure.latysh.quizzes.api.security;

import org.springframework.http.HttpStatus;

/** A request refused by a limit that could only be checked once its body was read. */
public class RateLimitException extends RuntimeException {
    private final HttpStatus status;

    RateLimitException(HttpStatus status, String message) {
        super(message);
        this.status = status;
    }

    RateLimitException(HttpStatus status, String message, Throwable cause) {
        super(message, cause);
        this.status = status;
    }

    public HttpStatus status() {
        return status;
    }
}
