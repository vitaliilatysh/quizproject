package ua.nure.latysh.quizzes.api.quiz;

import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import ua.nure.latysh.quizzes.api.support.ResourceNotFoundException;

import java.util.Collection;
import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

/**
 * Reads run in one read-only transaction so that every statement a request
 * issues sees the same snapshot. Without this each repository call opened its
 * own session on its own connection, so a multi-query read could observe a
 * database that changed underneath it.
 *
 * <p>The isolation level is pinned rather than inherited because sharing a
 * transaction is not by itself enough: under {@code READ COMMITTED} every
 * statement takes a fresh snapshot, so a concurrent commit is still visible
 * between two queries of the same read. MySQL defaults to repeatable read and
 * would behave correctly by accident; stating it here keeps the guarantee from
 * depending on how a given database happens to be configured.
 *
 * <p>This service only reads. A method that writes needs its own
 * {@code @Transactional}, because under a read-only transaction Hibernate
 * never flushes and a modified entity is discarded without an error — and it
 * must name the isolation level again. A method annotation replaces the class
 * annotation rather than adding to it, so a bare {@code @Transactional} would
 * drop the pin above without saying so.
 */
@Service
@Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
public class QuizQueryService {
    private final QuizRepository quizRepository;
    private final QuestionRepository questionRepository;

    public QuizQueryService(QuizRepository quizRepository, QuestionRepository questionRepository) {
        this.quizRepository = quizRepository;
        this.questionRepository = questionRepository;
    }

    /**
     * Lists quizzes narrowed by an optional name or subject substring and an
     * optional set of level labels.
     *
     * <p>Filtering happens here rather than in the browser because the endpoint
     * is paginated: narrowing a single page client-side would hide every match
     * on the other pages.
     *
     * <p>Level labels are matched as stored ({@code low}, {@code medium},
     * {@code high}, {@code advanced}) rather than as the three buckets the web
     * client offers. A caller that groups several labels under one control sends
     * them all, which keeps the closed set in the database from being narrowed
     * to whatever one UI happens to display.
     */
    public Page<QuizResponse> findAll(String search, Collection<String> complexities, Pageable pageable) {
        Page<Quiz> quizzes = quizRepository.findCatalogue(
                QuizSpecifications.matching(search, complexities)
                        .and(QuizSpecifications.notArchived()).and(QuizSpecifications.hasQuestions()), pageable);
        Map<Integer, Long> questionCounts = questionCountsByQuizId(quizzes.getContent());
        return quizzes.map(quiz -> toResponse(quiz, questionCounts.getOrDefault(quiz.getId(), 0L)));
    }

    /**
     * Totals for the whole catalogue, for callers that show a summary without
     * loading every quiz to compute one. A paginated list cannot answer this:
     * X-Total-Count reports how many quizzes match, never how many distinct
     * subjects they span.
     */
    public QuizCatalogueSummary summary() {
        return new QuizCatalogueSummary(
                quizRepository.count(QuizSpecifications.notArchived().and(QuizSpecifications.hasQuestions())),
                quizRepository.countDistinctSubjects());
    }

    public QuizResponse findById(int quizId) {
        Quiz quiz = quizRepository.findByIdFetchingSubjectAndLevel(quizId)
                .filter(value -> !value.isArchived())
                .orElseThrow(() -> new ResourceNotFoundException("Quiz " + quizId + " was not found"));
        return toResponse(quiz, questionRepository.countByQuiz_Id(quizId));
    }

    private Map<Integer, Long> questionCountsByQuizId(List<Quiz> quizzes) {
        if (quizzes.isEmpty()) {
            return Map.of();
        }
        List<Integer> quizIds = quizzes.stream().map(Quiz::getId).toList();
        return questionRepository.countAllGroupedByQuizIds(quizIds).stream()
                .collect(Collectors.toMap(
                        QuestionRepository.QuizQuestionCount::getQuizId,
                        QuestionRepository.QuizQuestionCount::getTotal));
    }

    private static QuizResponse toResponse(Quiz quiz, long totalQuestions) {
        return new QuizResponse(
                quiz.getId(),
                quiz.getName(),
                quiz.getSubject().getName(),
                quiz.getLevel().getLabel(),
                quiz.getTimeToPass(),
                (int) totalQuestions);
    }
}
