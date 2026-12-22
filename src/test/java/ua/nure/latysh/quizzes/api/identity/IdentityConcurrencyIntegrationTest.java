package ua.nure.latysh.quizzes.api.identity;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.test.context.bean.override.mockito.MockitoSpyBean;
import org.springframework.test.web.servlet.MockMvc;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.mysql.MySQLContainer;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;

import java.util.List;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.doAnswer;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;

/** Two requests that arrive together, on the database whose locks decide between them. */
@Testcontainers
@SpringBootTest(properties = {
        "quiz.security.rate-limit.backend=memory",
        "quiz.security.jwt-secret=cXVpei1pZGVudGl0eS1jb25jdXJyZW5jeS10ZXN0LXNlY3JldA==",
        "quiz.security.allowed-origins=https://app.example.test"
})
@AutoConfigureMockMvc
class IdentityConcurrencyIntegrationTest {
    private static final String PASSWORD = "ConcurrentPass1";

    @Container
    @ServiceConnection
    private static final MySQLContainer MYSQL = new MySQLContainer("mysql:8.4")
            .withDatabaseName("tests_db").withUsername("quiz").withPassword("quiz-password");

    @Autowired private MockMvc mvc;
    @Autowired private ObjectMapper objectMapper;
    @Autowired private JdbcTemplate jdbc;
    @Autowired private RefreshTokenHasher hasher;
    @MockitoSpyBean private PasswordEncoder encoder;

    /**
     * The second refresh waits for the first, then finds its token replaced a
     * moment ago. That is a retry rather than a replay, so both are answered
     * and the token of the later one is the session's.
     */
    @Test
    void simultaneousRefreshesWithOneTokenLeaveOneUsableSession() throws Exception {
        JsonNode original = body(register("refreshrace"));
        String token = original.get("refreshToken").asString();
        String sessionId = token.substring(0, token.indexOf('.'));

        List<MockHttpServletResponse> responses = together(() -> refresh(token), () -> refresh(token));

        assertThat(responses).extracting(MockHttpServletResponse::getStatus).containsExactly(200, 200);
        String stored = jdbc.queryForObject(
                "SELECT token_hash FROM refresh_sessions WHERE id = ?", String.class, sessionId);
        List<JsonNode> issued = List.of(body(responses.get(0)), body(responses.get(1)));
        List<JsonNode> current = issued.stream()
                .filter(tokens -> hasher.matches(tokens.get("refreshToken").asString(), stored))
                .toList();
        assertThat(current).hasSize(1);
        assertThat(jdbc.queryForObject(
                "SELECT revoked_at IS NULL FROM refresh_sessions WHERE id = ?", Boolean.class, sessionId)).isTrue();
        assertThat(mvc.perform(get("/api/v1/users/me").header(HttpHeaders.AUTHORIZATION,
                        "Bearer " + current.getFirst().get("accessToken").asString()))
                .andReturn().getResponse().getStatus()).isEqualTo(200);
        assertThat(refresh(current.getFirst().get("refreshToken").asString()).getStatus()).isEqualTo(200);
    }

    /** Both pass every check before either has written, so only the unique key can choose. */
    @Test
    void simultaneousRegistrationsOfOneUsernameCreateOneAccount() throws Exception {
        var bothReadyToSave = new CyclicBarrier(2);
        doAnswer(invocation -> {
            Object encoded = invocation.callRealMethod();
            bothReadyToSave.await(10, TimeUnit.SECONDS);
            return encoded;
        }).when(encoder).encode(PASSWORD);

        List<MockHttpServletResponse> responses =
                together(() -> register("samename"), () -> register("samename"));

        assertThat(responses).extracting(MockHttpServletResponse::getStatus)
                .containsExactlyInAnyOrder(201, 409);
        MockHttpServletResponse refused = responses.stream()
                .filter(response -> response.getStatus() == 409).findFirst().orElseThrow();
        assertThat(body(refused).get("message").asString()).isEqualTo("Username is already registered");
        assertThat(jdbc.queryForObject(
                "SELECT COUNT(*) FROM users WHERE login = 'samename'", Integer.class)).isEqualTo(1);
        assertThat(jdbc.queryForObject("""
                SELECT COUNT(*) FROM refresh_sessions session
                JOIN users account ON account.id = session.user_id
                WHERE account.login = 'samename'
                """, Integer.class)).isEqualTo(1);
    }

    private static List<MockHttpServletResponse> together(
            Callable<MockHttpServletResponse> first, Callable<MockHttpServletResponse> second) throws Exception {
        var start = new CyclicBarrier(2);
        try (var pool = Executors.newFixedThreadPool(2)) {
            var firstResponse = pool.submit(() -> {
                start.await(10, TimeUnit.SECONDS);
                return first.call();
            });
            var secondResponse = pool.submit(() -> {
                start.await(10, TimeUnit.SECONDS);
                return second.call();
            });
            return List.of(firstResponse.get(30, TimeUnit.SECONDS), secondResponse.get(30, TimeUnit.SECONDS));
        }
    }

    private MockHttpServletResponse register(String username) throws Exception {
        return send("/api/v1/auth/register", Map.of(
                "username", username, "firstName", "Test", "lastName", "User", "password", PASSWORD));
    }

    private MockHttpServletResponse refresh(String token) throws Exception {
        return send("/api/v1/auth/refresh", Map.of("refreshToken", token));
    }

    private MockHttpServletResponse send(String path, Map<String, String> content) throws Exception {
        return mvc.perform(post(path)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(content)))
                .andReturn().getResponse();
    }

    private JsonNode body(MockHttpServletResponse response) throws Exception {
        return objectMapper.readTree(response.getContentAsString());
    }
}
