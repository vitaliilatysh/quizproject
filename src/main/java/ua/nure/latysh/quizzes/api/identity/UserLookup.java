package ua.nure.latysh.quizzes.api.identity;

import java.util.Optional;

/** Account lookup exposed to other features without account persistence operations. */
public interface UserLookup {
    Optional<UserAccount> findByLogin(String login);
}
