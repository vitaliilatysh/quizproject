package ua.nure.latysh.quizzes.api.quiz;

import jakarta.persistence.LockModeType;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.domain.Pageable;
import org.springframework.data.domain.Sort;
import org.springframework.data.jpa.domain.Specification;
import org.springframework.data.jpa.repository.EntityGraph;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.JpaSpecificationExecutor;
import org.springframework.data.jpa.repository.Lock;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

import java.util.Optional;

public interface QuizRepository extends JpaRepository<Quiz, Integer>, JpaSpecificationExecutor<Quiz> {
    /** Fetch the two to-one relations without putting fetch joins in the count specification. */
    @Override
    @EntityGraph(attributePaths = {"subject", "level"})
    Page<Quiz> findAll(Specification<Quiz> specification, Pageable pageable);

    /** Stable catalogue ordering for both paginated and full-list callers. */
    default Page<Quiz> findCatalogue(Specification<Quiz> specification, Pageable pageable) {
        Sort order = Sort.by("id");
        Pageable ordered = pageable.isPaged()
                ? PageRequest.of(pageable.getPageNumber(), pageable.getPageSize(), order)
                : Pageable.unpaged(order);
        return findAll(specification, ordered);
    }

    /**
     * Counts subjects represented in the public catalogue. Subjects whose
     * quizzes have no questions are only visible to administrators.
     */
    @Query("SELECT COUNT(DISTINCT q.quiz.subject.id) FROM Question q WHERE q.quiz.archived = false")
    long countDistinctSubjects();

    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query("SELECT q FROM Quiz q WHERE q.id = :quizId")
    Optional<Quiz> findByIdForUpdate(@Param("quizId") int quizId);

    /** Resolve the owning quiz with a current locking read, before opening an MVCC snapshot. */
    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query("SELECT question.quiz FROM Question question WHERE question.id = :questionId")
    Optional<Quiz> findByQuestionIdForUpdate(@Param("questionId") int questionId);

    boolean existsByIdAndArchivedFalse(Integer quizId);

    @Query("SELECT q FROM Quiz q JOIN FETCH q.subject JOIN FETCH q.level WHERE q.id = :quizId")
    Optional<Quiz> findByIdFetchingSubjectAndLevel(@Param("quizId") int quizId);

    boolean existsBySubject_Id(Integer subjectId);
}
