package ua.nure.latysh.quizzes.api.identity;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.FetchType;
import jakarta.persistence.Id;
import jakarta.persistence.JoinColumn;
import jakarta.persistence.ManyToOne;
import jakarta.persistence.Table;

import java.time.Instant;
import java.util.Optional;

@Entity
@Table(name = "refresh_sessions")
public class RefreshSession {
    @Id
    @Column(length = 36)
    private String id;

    @ManyToOne(fetch = FetchType.LAZY)
    @JoinColumn(name = "user_id", nullable = false)
    private UserAccount user;

    @Column(name = "token_hash", nullable = false, length = 64)
    private String tokenHash;

    @Column(name = "created_at", nullable = false)
    private Instant createdAt;

    @Column(name = "last_used_at")
    private Instant lastUsedAt;

    @Column(name = "expires_at", nullable = false)
    private Instant expiresAt;

    @Column(name = "revoked_at")
    private Instant revokedAt;

    @Column(name = "previous_token_hash", length = 64)
    private String previousTokenHash;

    @Column(name = "previous_token_valid_until")
    private Instant previousTokenValidUntil;

    protected RefreshSession() {
    }

    public RefreshSession(
            String id, UserAccount user, String tokenHash, Instant createdAt, Instant expiresAt) {
        this.id = id;
        this.user = user;
        this.tokenHash = tokenHash;
        this.createdAt = createdAt;
        this.expiresAt = expiresAt;
    }

    public UserAccount getUser() {
        return user;
    }

    public String getTokenHash() {
        return tokenHash;
    }

    public Instant getExpiresAt() {
        return expiresAt;
    }

    public Instant getRevokedAt() {
        return revokedAt;
    }

    /** The hash of the token replaced last, while a client may still retry with it. */
    public Optional<String> getRetryableTokenHash(Instant now) {
        return previousTokenValidUntil != null && now.isBefore(previousTokenValidUntil)
                ? Optional.of(previousTokenHash)
                : Optional.empty();
    }

    /** Replaces the current token, which stays retryable until {@code retryableUntil}. */
    public void rotate(String tokenHash, Instant lastUsedAt, Instant expiresAt, Instant retryableUntil) {
        this.previousTokenHash = this.tokenHash;
        this.previousTokenValidUntil = retryableUntil;
        reissue(tokenHash, lastUsedAt, expiresAt);
    }

    /**
     * Replaces a token its client never received. The retry window is left as
     * the original rotation set it, so retrying cannot keep it open.
     */
    public void reissue(String tokenHash, Instant lastUsedAt, Instant expiresAt) {
        this.tokenHash = tokenHash;
        this.lastUsedAt = lastUsedAt;
        this.expiresAt = expiresAt;
    }

    public void revoke(Instant revokedAt) {
        this.revokedAt = revokedAt;
    }
}
