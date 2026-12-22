package ua.nure.latysh.quizzes.api.identity;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.stereotype.Component;
import ua.nure.latysh.quizzes.api.security.AccountRateLimiter;

import java.util.Locale;

/** Charges a password check to the account it is aimed at, before the password is looked at. */
@Component
public class PasswordAttemptGuard {
    private final UserLookup users;
    private final AccountRateLimiter rateLimiter;

    public PasswordAttemptGuard(UserLookup users, AccountRateLimiter rateLimiter) {
        this.users = users;
        this.rateLimiter = rateLimiter;
    }

    /**
     * The budget belongs to the stored login rather than to the submitted text.
     * MySQL matches logins without regard to case or accents, so "olena",
     * "OLENA" and "ólena" are one account, and counting the text would give
     * every spelling its own allowance.
     */
    public void check(String username, HttpServletRequest request, HttpServletResponse response) {
        String account = users.findByLogin(username)
                .map(UserAccount::getLogin)
                .orElseGet(() -> username.toLowerCase(Locale.ROOT));
        rateLimiter.acquire(account, request, response);
    }
}
