package ua.nure.latysh.quizzes.api;

import org.hibernate.SessionFactory;
import org.hibernate.stat.Statistics;
import org.junit.jupiter.api.Test;
import org.springframework.data.domain.Pageable;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import ua.nure.latysh.quizzes.api.quiz.Answer;
import ua.nure.latysh.quizzes.api.quiz.Question;
import ua.nure.latysh.quizzes.api.result.ResultAdminService;
import ua.nure.latysh.quizzes.api.result.ResultQueryService;
import ua.nure.latysh.quizzes.api.result.ResultResponse;

import java.util.function.Consumer;

import static org.assertj.core.api.Assertions.assertThat;

@Transactional(isolation = Isolation.REPEATABLE_READ)
class FeatureReadModelContractTest extends ApiContractTestBase {
    @Test
    void issuingASnapshotDoesNotHydrateLiveQuestionOrAnswerEntities() {
        observeStatistics(statistics -> {
            var issued = attemptService.start(1, "student");

            assertThat(issued.questions()).isNotEmpty().allSatisfy(question ->
                    assertThat(question.answers()).isNotEmpty());
            assertThat(statistics.getEntityStatistics(Question.class.getName()).getLoadCount()).isZero();
            assertThat(statistics.getEntityStatistics(Answer.class.getName()).getLoadCount()).isZero();
        });
    }

    @Test
    void reportingReadsScalarRowsWithoutHydratingPersistenceEntities() {
        var personal = applicationContext.getBean(ResultQueryService.class);
        var administrative = applicationContext.getBean(ResultAdminService.class);
        observeStatistics(statistics -> {
            assertThat(personal.findCompletedByUsername("student", Pageable.unpaged()).getContent())
                    .extracting(ResultResponse::quizName).contains("Java syntax");
            assertThat(administrative.results(null, null, Pageable.unpaged()).getContent()).isNotEmpty();
            assertThat(personal.summarizeCompletedByUsername("student").totalAttempts()).isPositive();
            assertThat(statistics.getEntityLoadCount())
                    .as("reporting must not load mutable attempts, quizzes or accounts").isZero();
        });
    }

    private void observeStatistics(Consumer<Statistics> check) {
        Statistics statistics = entityManagerFactory.unwrap(SessionFactory.class).getStatistics();
        boolean enabled = statistics.isStatisticsEnabled();
        statistics.setStatisticsEnabled(true);
        statistics.clear();
        try {
            check.accept(statistics);
        } finally {
            statistics.clear();
            statistics.setStatisticsEnabled(enabled);
        }
    }
}
