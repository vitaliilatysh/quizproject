package ua.nure.latysh.quizzes.api.attempt;

import jakarta.persistence.LockModeType;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Lock;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

import java.util.Optional;

public interface AttemptRepository extends JpaRepository<Attempt, Integer> {
    @Query("SELECT a FROM Attempt a JOIN FETCH a.quiz WHERE a.id = :id AND a.user.login = :login")
    Optional<Attempt> findByIdAndUserLogin(@Param("id") Integer id, @Param("login") String login);

    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query("SELECT a FROM Attempt a JOIN FETCH a.quiz WHERE a.id = :id AND a.user.login = :login")
    Optional<Attempt> findByIdAndUserLoginForUpdate(@Param("id") Integer id, @Param("login") String login);
}
