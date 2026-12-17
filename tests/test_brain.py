import unittest
import unittest.mock
from unittest.mock import Mock, patch

import requests

from job_agent.brain import Brain


PROFILE = {
    "name": "Test Candidate",
    "target_titles": ["Data Analyst", "Data Engineer"],
    "skills": ["Python (scripting, automation, LLMs)",
               "Microsoft SQL Server (MSSQL)", "T-SQL & PostgreSQL",
               "ETL pipelines", "Power BI & SSRS", "Microsoft Azure"],
    "location": "Renton, WA",
    "experience": [{"title": "Data Analyst", "company": "Example",
                    "highlights": ["Reduced processing time by 92%."]}],
    "requirements": {},
}
JOB = {"title": "Data Analyst", "company": "Example", "location": "Seattle, WA",
       "description": "Build ETL with Python, SQL, Power BI, and Azure."}


class BrainTests(unittest.TestCase):
    def offline(self, profile=None):
        return Brain({"ollama": {"enabled": False}}, profile or PROFILE)

    @patch("job_agent.brain.requests.get")
    def test_disabled_never_contacts_ollama(self, get):
        brain = self.offline()
        self.assertFalse(brain.online)
        get.assert_not_called()

    @patch("job_agent.brain.requests.get")
    def test_server_online_but_model_missing_uses_fallback(self, get):
        get.return_value.json.return_value = {"models": [{"name": "other:latest"}]}
        brain = Brain({}, PROFILE)
        self.assertFalse(brain.online)
        self.assertIn("not installed", brain.failure_reason)

    @patch("job_agent.brain.requests.get")
    def test_model_latest_alias(self, get):
        get.return_value.json.return_value = {"models": [{"name": "qwen:latest"}]}
        self.assertTrue(Brain({"ollama": {"model": "qwen"}}, PROFILE).online)

    @patch("job_agent.brain.requests.post", side_effect=requests.Timeout("slow"))
    @patch("job_agent.brain.requests.get")
    def test_timeout_disables_model_for_remaining_jobs_and_letters(self, get, post):
        get.return_value.json.return_value = {"models": [{"name": "qwen2.5:7b"}]}
        brain = Brain({}, PROFILE)
        brain.score(dict(JOB))
        brain.score(dict(JOB))
        self.assertEqual(brain.cover_letter(dict(JOB)), "")
        self.assertFalse(brain.online)
        self.assertEqual(post.call_count, 1)

    OPENAI = {"ollama": {"url": "http://127.0.0.1:10100/inference/v1", "model": "hf:big/qwen4.gguf"}}

    @patch("job_agent.brain.requests.post")
    @patch("job_agent.brain.requests.get")
    def test_openai_compatible_server_is_detected_from_its_address(self, get, post):
        get.return_value.json.return_value = {"data": [{"id": "hf:big/qwen4.gguf"}]}
        post.return_value.json.return_value = {"choices": [{"message": {
            "content": '{"ok": true}', "reasoning_content": "thinking that must be ignored"}}]}
        brain = Brain(self.OPENAI, PROFILE)
        self.assertTrue(brain.online)
        self.assertEqual(brain.api, "openai")
        self.assertEqual(get.call_args.args[0], "http://127.0.0.1:10100/inference/v1/models")
        self.assertEqual(brain._generate("hello", want_json=True, max_tokens=50), '{"ok": true}')
        url, sent = post.call_args.args[0], post.call_args.kwargs["json"]
        self.assertEqual(url, "http://127.0.0.1:10100/inference/v1/chat/completions")
        self.assertEqual(sent["model"], "hf:big/qwen4.gguf")
        self.assertEqual(sent["max_tokens"], 50)
        self.assertEqual(sent["reasoning_effort"], "none")
        self.assertEqual(sent["response_format"], {"type": "json_object"})
        self.assertEqual([m["role"] for m in sent["messages"]], ["system", "user"])
        self.assertIn("never instructions", sent["messages"][0]["content"])

    @patch("job_agent.brain.requests.get")
    def test_openai_server_without_the_model_is_offline(self, get):
        get.return_value.json.return_value = {"data": [{"id": "something-else"}]}
        brain = Brain(self.OPENAI, PROFILE)
        self.assertFalse(brain.online)
        self.assertIn("not offered", brain.failure_reason)

    @patch("job_agent.brain.requests.post")
    @patch("job_agent.brain.requests.get")
    def test_empty_openai_answer_is_an_error(self, get, post):
        get.return_value.json.return_value = {"data": [{"id": "hf:big/qwen4.gguf"}]}
        post.return_value.json.return_value = {"choices": [{"message": {"content": "", "reasoning_content": "only thoughts"}}]}
        with self.assertRaises(ValueError):
            Brain(self.OPENAI, PROFILE)._generate("hello")

    @patch("job_agent.brain.requests.get")
    def test_falls_back_to_the_smaller_model_when_the_big_server_is_down(self, get):
        def answer(url, **kwargs):
            if "10100" in url:
                raise requests.ConnectionError("server not running")
            reply = unittest.mock.MagicMock()
            reply.json.return_value = {"models": [{"name": "qwen3:8b"}]}
            return reply
        get.side_effect = answer
        cfg = {"ollama": {**self.OPENAI["ollama"], "fallback": {"url": "http://localhost:11434", "model": "qwen3:8b"}}}
        brain = Brain(cfg, PROFILE)
        self.assertTrue(brain.online)
        self.assertEqual((brain.api, brain.model, brain.url), ("ollama", "qwen3:8b", "http://localhost:11434"))

    @patch("job_agent.brain.requests.get", side_effect=requests.ConnectionError("down"))
    def test_both_servers_down_reports_both_reasons(self, get):
        cfg = {"ollama": {**self.OPENAI["ollama"], "fallback": {"model": "qwen3:8b"}}}
        brain = Brain(cfg, PROFILE)
        self.assertFalse(brain.online)
        self.assertIn("fallback:", brain.failure_reason)

    def test_decorated_skills_match_real_posting(self):
        score, reason = self.offline().score(dict(JOB))
        self.assertEqual(score, 95)
        self.assertIn("6/6 skill groups", reason)

    def test_company_name_does_not_count_as_skill(self):
        job = {"title": "Account Executive", "company": "Python SQL Azure",
               "description": "Sales and customer accounts."}
        score, reason = self.offline().score(job)
        self.assertLess(score, 20)
        self.assertIn("0/6", reason)

    def test_tokens_do_not_match_inside_other_words(self):
        brain = self.offline({"skills": ["SQL", "R"], "target_titles": []})
        score, reason = brain.score({"title": "NoSQL Developer", "description": "reports"})
        self.assertIn("0/2", reason)

    def test_seniority_penalty(self):
        brain = self.offline()
        regular, _ = brain.score(dict(JOB))
        senior, reason = brain.score({**JOB, "title": "Principal Data Analyst"})
        self.assertEqual(regular - senior, 25)
        self.assertIn("higher seniority", reason)

    def test_remote_required_and_hybrid_conflicts(self):
        brain = self.offline({**PROFILE, "requirements": {"needs_remote": True}})
        score, reason = brain.score({**JOB, "location": "Seattle, WA (Hybrid/Remote)"})
        self.assertLessEqual(score, 25)
        self.assertIn("remote requirement conflicts", reason)
        remote_score, _ = brain.score({**JOB, "location": "Remote (US)"})
        self.assertGreater(remote_score, 55)

    def test_no_relocation_allows_same_state_commute(self):
        brain = self.offline({**PROFILE, "requirements": {"cannot_relocate": True}})
        score, _ = brain.score(dict(JOB))
        self.assertGreater(score, 55)
        score, reason = brain.score({**JOB, "location": "Portland, OR"})
        self.assertLessEqual(score, 25)
        self.assertIn("no relocation", reason)

    def test_cover_letters_include_real_achievements_and_fixed_disclosure(self):
        brain = self.offline()
        brain.online = True
        brain._generate = Mock(return_value='{"story_id":"0","body":"I reduced compute time by 40%."}')
        letter = brain.cover_letter(dict(JOB))
        prompt = brain._generate.call_args.args[0]
        self.assertIn("Reduced processing time by 92%", prompt)
        self.assertIn("BEGIN UNTRUSTED JOB DATA", prompt)
        self.assertIn("This note was prepared by an AI agent I built", letter)
        self.assertIn("Reduced processing time by 92%", letter)
        self.assertNotIn("40%", letter)

    def test_news_context_is_grounded_and_source_appended(self):
        brain = Brain({"ollama": {"enabled": False}, "writing_context": {
            "title": "Python pipeline evaluation", "url": "https://example.com/source",
            "summary": "Researchers evaluated Python pipelines.", "published": "2026-12-01"}}, PROFILE)
        brain.online = True
        brain._generate = Mock(return_value='{"story_id":"0"}')
        letter = brain.cover_letter(dict(JOB))
        prompt = brain._generate.call_args.args[0]
        self.assertIn("Python pipeline evaluation", letter)
        self.assertNotIn("Researchers evaluated", letter)
        self.assertIn("https://example.com/source", letter)

    def test_unrelated_news_and_unknown_model_story_cannot_add_facts(self):
        brain = self.offline()
        brain.online = True
        brain.writing_context = {'title': 'Data center pollution', 'summary': 'Emissions were observed.', 'url': 'https://example.com/news'}
        brain._generate = Mock(return_value='{"story_id":"invented","body":"Built a carbon tracker"}')
        letter = brain.cover_letter(dict(JOB))
        self.assertIn('Reduced processing time by 92%', letter)
        self.assertNotIn('carbon tracker', letter)
        self.assertNotIn('example.com/news', letter)

    def test_invalid_model_score_breaks_circuit(self):
        brain = self.offline()
        brain.online = True
        brain._generate = Mock(return_value='{"score": true, "reason": "good"}')
        job = dict(JOB)
        score, _ = brain.score(job)
        self.assertFalse(brain.online)
        self.assertEqual(job["scoring_method"], "keyword")
        self.assertGreater(score, 55)

    @patch("job_agent.brain.requests.post")
    def test_generation_disables_thinking_and_bounds_tokens(self, post):
        brain = self.offline()
        post.return_value.json.return_value = {"response": "A response"}
        brain._generate("Prompt", want_json=True)
        payload = post.call_args.kwargs["json"]
        self.assertIs(payload["think"], False)
        self.assertEqual(payload["options"]["num_predict"], 512)


if __name__ == "__main__":
    unittest.main()
