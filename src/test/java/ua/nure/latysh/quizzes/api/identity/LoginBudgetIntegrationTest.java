package ua.nure.latysh.quizzes.api.identity;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.mysql.MySQLContainer;
import tools.jackson.databind.ObjectMapper;

import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;

/** The default login limits, on the database whose collation decides which logins are one account. */
@Testcontainers
@SpringBootTest(properties = {
        "quiz.security.rate-limit.backend=memory",
        "quiz.security.jwt-secret=cXVpei1sb2dpbi1idWRnZXQtdGVzdC1zZWNyZXQtMzItYnl0ZXM=",
        "quiz.security.allowed-origins=https://app.example.test"
})
@AutoConfigureMockMvc
class LoginBudgetIntegrationTest {
    private static final String PASSWORD = "ClassroomPass1";

    @Container
    @ServiceConnection
    private static final MySQLContainer MYSQL = new MySQLContainer("mysql:8.4")
            .withDatabaseName("tests_db").withUsername("quiz").withPassword("quiz-password");

    @Autowired private MockMvc mvc;
    @Autowired private ObjectMapper objectMapper;

    @Test
    void aClassSignsInFromOneAddressWithinAMinute() throws Exception {
        for (int pupil = 0; pupil < 30; pupil++) {
            assertThat(register("pupil" + pupil, "198.51.100.1")).isEqualTo(201);
        }
        for (int pupil = 0; pupil < 30; pupil++) {
            assertThat(login("pupil" + pupil, PASSWORD, "198.51.100.2")).isEqualTo(200);
        }
    }

    @Test
    void everySpellingOfALoginSpendsOneBudget() throws Exception {
        assertThat(register("olenka", "198.51.100.3")).isEqualTo(201);

        for (String spelling : List.of("olenka", "OLENKA", "Olenka", "ólenka", "olénka")) {
            assertThat(login(spelling, "wrong-password", "198.51.100.4")).isEqualTo(401);
        }

        assertThat(login("oLENKA", PASSWORD, "198.51.100.4")).isEqualTo(429);
        assertThat(login("ólenka", PASSWORD, "198.51.100.5"))
                .as("the accented spelling reaches the same account").isEqualTo(200);
    }

    private int register(String username, String address) throws Exception {
        return send("/api/v1/auth/register", address, Map.of(
                "username", username, "firstName", "Test", "lastName", "User", "password", PASSWORD));
    }

    private int login(String username, String password, String address) throws Exception {
        return send("/api/v1/auth/login", address, Map.of("username", username, "password", password));
    }

    private int send(String path, String address, Map<String, String> content) throws Exception {
        return mvc.perform(post(path)
                        .with(request -> {
                            request.setRemoteAddr(address);
                            return request;
                        })
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(content)))
                .andReturn().getResponse().getStatus();
    }
}
