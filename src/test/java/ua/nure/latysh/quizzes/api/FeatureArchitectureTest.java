package ua.nure.latysh.quizzes.api;

import com.tngtech.archunit.core.domain.JavaClass;
import com.tngtech.archunit.core.domain.JavaClasses;
import com.tngtech.archunit.core.importer.ClassFileImporter;
import com.tngtech.archunit.core.importer.ImportOption;
import com.tngtech.archunit.library.dependencies.SliceAssignment;
import com.tngtech.archunit.library.dependencies.SliceIdentifier;
import org.junit.jupiter.api.Test;
import org.springframework.data.repository.Repository;

import java.util.ArrayList;
import java.util.List;

import static com.tngtech.archunit.library.dependencies.SlicesRuleDefinition.slices;
import static org.assertj.core.api.Assertions.assertThat;

/** Guards the four business features, independently of Spring's infrastructure wiring. */
class FeatureArchitectureTest {
    private static final String ROOT = "ua.nure.latysh.quizzes.api";
    private static final List<String> FEATURES = List.of("identity", "quiz", "attempt", "result");
    private static final JavaClasses CLASSES = new ClassFileImporter()
            .withImportOption(new ImportOption.DoNotIncludeTests()).importPackages(ROOT);

    @Test
    void businessFeatureDependenciesAreAcyclic() {
        slices().assignedFrom(new SliceAssignment() {
            @Override
            public SliceIdentifier getIdentifierOf(JavaClass type) {
                String feature = featureOf(type);
                return feature == null ? SliceIdentifier.ignore() : SliceIdentifier.of(feature);
            }

            @Override
            public String getDescription() {
                return "identity, quiz, attempt and result features";
            }
        }).should().beFreeOfCycles().check(CLASSES);
    }

    @Test
    void businessFeaturesOnlyAccessTheirOwnRepositories() {
        var violations = new ArrayList<String>();
        for (JavaClass source : CLASSES) {
            String owner = featureOf(source);
            if (owner == null) {
                continue;
            }
            for (var dependency : source.getDirectDependenciesFromSelf()) {
                JavaClass target = dependency.getTargetClass();
                String targetOwner = featureOf(target);
                if (targetOwner != null && !targetOwner.equals(owner)
                        && target.isAssignableTo(Repository.class)) {
                    violations.add(dependency.getDescription());
                }
            }
        }
        assertThat(violations).as("features must use their neighbour's lookup/source API").isEmpty();
    }

    private static String featureOf(JavaClass type) {
        return FEATURES.stream().filter(feature -> type.getPackageName().equals(ROOT + "." + feature)
                || type.getPackageName().startsWith(ROOT + "." + feature + ".")).findFirst().orElse(null);
    }
}
