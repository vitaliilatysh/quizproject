package ua.nure.latysh.quizzes.api;

import org.junit.jupiter.api.Test;
import org.springframework.http.HttpHeaders;
import org.springframework.transaction.annotation.Transactional;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

class PublicQuizVisibilityContractTest extends ApiContractTestBase {
    @Test
    @Transactional
    void hidesEmptyQuizzesBeforePagingButKeepsThemInAdministration() throws Exception {
        jdbcTemplate.update("INSERT INTO quizzes (id, name, time_to_pass, level_id, subject_id)"
                + " VALUES (3, 'Ready collections', 5, 2, 2)");
        jdbcTemplate.update("INSERT INTO questions VALUES (99, 'A collection question', 3)");

        // The empty quiz lies between two visible ids. Filtering a page in memory
        // would leave the second page empty and report three quizzes instead of two.
        for (int page = 0; page < 2; page++) {
            mockMvc.perform(catalogue("192.0.2.88").param("page", String.valueOf(page)).param("size", "1"))
                    .andExpect(status().isOk())
                    .andExpect(header().string("X-Total-Count", "2"))
                    .andExpect(header().string("X-Total-Pages", "2"))
                    .andExpect(jsonPath("$.length()").value(1))
                    .andExpect(jsonPath("$[0].id").value(page == 0 ? 1 : 3));
        }
        mockMvc.perform(catalogue("192.0.2.88").param("search", "Lists"))
                .andExpect(status().isOk())
                .andExpect(header().string("X-Total-Count", "0"))
                .andExpect(jsonPath("$.length()").value(0));
        mockMvc.perform(catalogue("192.0.2.88").param("complexity", "medium"))
                .andExpect(status().isOk())
                .andExpect(header().string("X-Total-Count", "1"))
                .andExpect(jsonPath("$[0].id").value(3));
        mockMvc.perform(get("/api/v1/quizzes/summary").with(from("192.0.2.88")))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.totalQuizzes").value(2))
                .andExpect(jsonPath("$.totalSubjects").value(2));

        String admin = login("admin", "secret123", "192.0.2.89");
        mockMvc.perform(get("/api/v1/admin/quizzes").header(HttpHeaders.AUTHORIZATION, bearer(admin)))
                .andExpect(status().isOk())
                .andExpect(header().string("X-Total-Count", "3"))
                .andExpect(jsonPath("$[1].id").value(2))
                .andExpect(jsonPath("$[1].totalQuestions").value(0));

        // Removing the last question removes that quiz and its subject from the
        // public totals; the draft and existing attempt metadata remain available.
        jdbcTemplate.update("DELETE FROM questions WHERE id = 99");
        mockMvc.perform(get("/api/v1/quizzes/summary").with(from("192.0.2.88")))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.totalQuizzes").value(1))
                .andExpect(jsonPath("$.totalSubjects").value(1));
        mockMvc.perform(get("/api/v1/quizzes/2").with(from("192.0.2.88")))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.totalQuestions").value(0));
    }
}
