package ua.nure.latysh.quizzes.api.quiz;

import ua.nure.latysh.quizzes.api.support.ResourceErrors;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminModels.QuizRequest;
import ua.nure.latysh.quizzes.api.quiz.QuizAdminModels.QuizResponse;

import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

/**
 * Quizzes themselves: listing them, and creating, editing or removing one.
 *
 * <p>Their questions are {@link QuestionAdminService}'s, which is the line
 * between the two: this service decides that a quiz exists and what it is
 * called, that one decides what it asks. Read and write methods explicitly
 * use REPEATABLE_READ isolation.
 */
@Service
@Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
public class QuizAdminService {
    private final QuizRepository quizRepository;
    private final QuestionRepository questionRepository;
    private final SubjectRepository subjectRepository;
    private final LevelRepository levelRepository;

    public QuizAdminService(
            QuizRepository quizRepository,
            QuestionRepository questionRepository,
            SubjectRepository subjectRepository,
            LevelRepository levelRepository) {
        this.quizRepository = quizRepository;
        this.questionRepository = questionRepository;
        this.subjectRepository = subjectRepository;
        this.levelRepository = levelRepository;
    }

    public Page<QuizResponse> quizzes(Pageable pageable) {
        Page<Quiz> quizzes = quizRepository.findCatalogue(QuizSpecifications.notArchived(), pageable);
        Map<Integer, Long> questionCounts = questionCountsByQuizId(quizzes.getContent());
        return quizzes.map(quiz -> toQuizResponse(quiz, questionCounts.getOrDefault(quiz.getId(), 0L)));
    }

    @Transactional(isolation = Isolation.REPEATABLE_READ)
    public QuizResponse createQuiz(QuizRequest request) {
        var quiz = new Quiz();
        save(quiz, request);
        return toQuizResponse(quiz, 0);
    }

    @Transactional(isolation = Isolation.REPEATABLE_READ)
    public QuizResponse updateQuiz(int quizId, QuizRequest request) {
        Quiz quiz = quizRepository.findByIdForUpdate(quizId)
                .filter(value -> !value.isArchived())
                .orElseThrow(() -> ResourceErrors.missing("Quiz", quizId));
        save(quiz, request);
        return toQuizResponse(quiz, questionRepository.countByQuiz_Id(quizId));
    }

    private void save(Quiz quiz, QuizRequest request) {
        Subject subject = requireSubject(request.subjectId());
        Level level = requireLevel(request.levelId());
        String name = request.name().trim();
        quiz.setName(name);
        quiz.setTimeToPass(request.timeToPassMinutes());
        quiz.setLevel(level);
        quiz.setSubject(subject);
        ResourceErrors.saveUnique("Quiz", name, () -> quizRepository.saveAndFlush(quiz));
    }

    /** Archives the catalogue entry while preserving owned attempts and their history. */
    @Transactional(isolation = Isolation.REPEATABLE_READ)
    public void deleteQuiz(int quizId) {
        Quiz quiz = quizRepository.findByIdForUpdate(quizId)
                .filter(value -> !value.isArchived())
                .orElseThrow(() -> ResourceErrors.missing("Quiz", quizId));
        quiz.archive();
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

    private static QuizResponse toQuizResponse(Quiz quiz, long totalQuestions) {
        return new QuizResponse(
                quiz.getId(),
                quiz.getName(),
                quiz.getTimeToPass(),
                quiz.getLevel().getId(),
                quiz.getLevel().getLabel(),
                quiz.getSubject().getId(),
                quiz.getSubject().getName(),
                (int) totalQuestions);
    }

    private Subject requireSubject(int subjectId) {
        return subjectRepository.findById(subjectId)
                .orElseThrow(() -> ResourceErrors.missing("Subject", subjectId));
    }

    private Level requireLevel(int levelId) {
        return levelRepository.findById(levelId)
                .orElseThrow(() -> ResourceErrors.missing("Level", levelId));
    }
}
