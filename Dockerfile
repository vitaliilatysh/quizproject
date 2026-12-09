# syntax=docker/dockerfile:1

# Build the portable JAR once on the builder's native architecture.
# Runtime stages still target each requested image platform.
FROM --platform=$BUILDPLATFORM eclipse-temurin:25-jdk-noble AS builder

WORKDIR /workspace

COPY gradlew gradlew.bat settings.gradle build.gradle gradle.lockfile ./
COPY gradle ./gradle

# Keep dependency resolution in a separate layer for faster rebuilds.
RUN sed -i 's/\r$//' gradlew \
    && chmod +x gradlew \
    && ./gradlew dependencies --no-daemon

COPY src ./src

RUN ./gradlew bootJar --no-daemon \
    && find build/libs -maxdepth 1 -type f -name '*.jar' ! -name '*-plain.jar' \
        -exec cp '{}' /workspace/quiz-api.jar ';' \
    && test -f /workspace/quiz-api.jar

FROM eclipse-temurin:25-jre-noble

LABEL org.opencontainers.image.source="https://github.com/vitaliilatysh/quizproject"

# Apply Ubuntu security fixes in the runtime layer before dropping privileges.
# Bump this value to refresh the cached upgrade layer when Trivy finds an OS fix.
ARG RUNTIME_SECURITY_REFRESH=2026-12-09
RUN test -n "$RUNTIME_SECURITY_REFRESH" \
    && apt-get update \
    && apt-get upgrade --yes --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 quiz \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /app \
        --shell /usr/sbin/nologin quiz

WORKDIR /app

COPY --from=builder --chown=10001:10001 /workspace/quiz-api.jar /app/quiz-api.jar

USER 10001:10001

# 8081 is the API. 9081 is actuator, and it is a separate port so that publishing
# the API does not publish the metrics registry along with it.
EXPOSE 8081 9081

ENTRYPOINT ["java", "-jar", "/app/quiz-api.jar"]
