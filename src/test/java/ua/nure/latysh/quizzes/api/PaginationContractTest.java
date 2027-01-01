package ua.nure.latysh.quizzes.api;

import org.junit.jupiter.api.Test;
import org.springframework.http.HttpHeaders;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;
import org.springframework.transaction.annotation.Transactional;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@Transactional
class PaginationContractTest extends ApiContractTestBase {
    @Test
    void omittedPagingBoundsEveryCollectionAndLeavesTheRemainingRowsAccessible() throws Exception {
        seedCollections();
        String reader = login("empty", "secret123", "192.0.2.200");
        String admin = login("admin", "secret123", "192.0.2.201");
        for (String path : collections()) {
            String token = path.contains("/admin/") ? admin : reader;
            var all = rows(request(path, token).param("size", "100"));
            var first = rows(request(path, token), 0, 20, all.size());
            var second = rows(request(path, token).param("page", "1"), 1, 20, all.size());
            assertThat(all.size()).as(path).isGreaterThan(20);
            assertThat(first.size()).as(path).isEqualTo(20);
            assertThat(second.size()).as(path).isEqualTo(all.size() - 20);
            for (int index = 0; index < all.size(); index++) {
                assertThat(index < 20 ? first.get(index) : second.get(index - 20))
                        .as(path + " row " + index).isEqualTo(all.get(index));
            }
            rows(request(path, token).param("page", "99"), 99, 20, all.size());
        }
        mockMvc.perform(request("/api/v1/results/me/summary", reader))
                .andExpect(status().isOk()).andExpect(jsonPath("$.totalAttempts").value(25));
        mockMvc.perform(get("/api/v1/quizzes/summary").with(from("192.0.2.202")))
                .andExpect(status().isOk()).andExpect(jsonPath("$.totalQuizzes").value(26));
    }

    @Test
    void everyCollectionRejectsInvalidBoundsAndAcceptsTheMaximumSize() throws Exception {
        String admin = login("admin", "secret123", "192.0.2.203");
        for (String path : collections()) {
            for (String[] invalid : List.of(new String[]{"page", "-1"},
                    new String[]{"size", "0"}, new String[]{"size", "101"})) {
                mockMvc.perform(request(path, admin).param(invalid[0], invalid[1]))
                        .andExpect(status().isBadRequest());
            }
            mockMvc.perform(request(path, admin).param("size", "100"))
                    .andExpect(status().isOk())
                    .andExpect(header().string("X-Page-Number", "0"))
                    .andExpect(header().string("X-Page-Size", "100"));
        }
    }

    private List<String> collections() {
        return List.of("/api/v1/quizzes", "/api/v1/results/me", "/api/v1/admin/quizzes",
                "/api/v1/admin/users", "/api/v1/admin/results");
    }

    private MockHttpServletRequestBuilder request(String path, String token) {
        return get(path).with(from("192.0.2.204")).header(HttpHeaders.AUTHORIZATION, bearer(token));
    }

    private tools.jackson.databind.JsonNode rows(MockHttpServletRequestBuilder request) throws Exception {
        return objectMapper.readTree(mockMvc.perform(request).andExpect(status().isOk())
                .andReturn().getResponse().getContentAsString());
    }

    private tools.jackson.databind.JsonNode rows(
            MockHttpServletRequestBuilder request, int page, int size, int total) throws Exception {
        return objectMapper.readTree(mockMvc.perform(request)
                .andExpect(status().isOk())
                .andExpect(header().string("X-Page-Number", Integer.toString(page)))
                .andExpect(header().string("X-Page-Size", Integer.toString(size)))
                .andExpect(header().string("X-Total-Count", Integer.toString(total)))
                .andExpect(header().string("X-Total-Pages", Integer.toString((total + size - 1) / size)))
                .andExpect(jsonPath("$").isArray())
                .andReturn().getResponse().getContentAsString());
    }

    private void seedCollections() {
        for (int index = 0; index < 25; index++) {
            int id = 10000 + index;
            jdbcTemplate.update("INSERT INTO quizzes (id, name, time_to_pass, level_id, subject_id) VALUES (?, ?, 5, 1, 1)",
                    id, "Paging quiz " + index);
            jdbcTemplate.update("INSERT INTO questions (id, question, quiz_id) VALUES (?, 'Paging question', ?)", id, id);
            jdbcTemplate.update("""
                    INSERT INTO users (login, password, first_name, last_name, register_date, status_id, role_id)
                    VALUES (?, 'unused', 'Paging', 'User', '2026-08-12 10:10:30', 1, 2)
                    """, "paging" + index);
            jdbcTemplate.update("""
                    INSERT INTO attempts (score, start_time, expires_at, end_time, completed, quiz_id, user_id)
                    VALUES (80, '2026-08-12 10:10:30', '2026-08-12 10:15:30', '2026-08-12 10:14:30', TRUE, 1, 3)
                    """);
        }
    }
}
