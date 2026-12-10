import unittest
from unittest.mock import Mock, patch
from job_agent.scrapers import greenhouse


class GreenhouseTests(unittest.TestCase):
    searches = [{'keywords': 'data analyst', 'location': 'Seattle, WA'}]

    def test_geography_uses_cities_and_us_remote_not_other_remote_countries(self):
        for place in ['Seattle, WA', 'Chicago, US Remote, SF, NYC, Seattle', 'Remote (U.S.)', 'Remote - United States', 'US']:
            self.assertTrue(greenhouse.location_matches(place, self.searches), place)
        for place in ['Remote - UK', 'Bengaluru', 'San Jose, CR', 'Toronto', 'Brussels']:
            self.assertFalse(greenhouse.location_matches(place, self.searches), place)

    @patch('job_agent.scrapers.greenhouse.requests.get')
    def test_matching_open_roles_include_real_dates_and_decoded_description(self, get):
        job = dict(id=123, title='Data Analyst', location={'name': 'Seattle, WA'},
                   absolute_url='https://example.com/jobs/123', updated_at='2026-12-08T12:00:00Z',
                   content='&lt;p&gt;Build Python &amp;amp; SQL pipelines.&lt;/p&gt;')
        get.return_value.json.return_value = {'jobs': [job, {**job, 'id': 2, 'title': 'Data Analyst Intern'},
            {**job, 'id': 3, 'location': {'name': 'Remote - UK'}}]}
        found = greenhouse.search_board('company', 'Company', self.searches)
        self.assertEqual(1, len(found))
        self.assertEqual('greenhouse:company:123', found[0]['id'])
        self.assertEqual('Updated 2026-12-08', found[0]['posted'])
        self.assertEqual('Build Python & SQL pipelines.', found[0]['description'])

    @patch('job_agent.scrapers.greenhouse.requests.get')
    def test_bad_payload_and_http_errors_surface(self, get):
        get.return_value.json.return_value = {'unexpected': []}
        with self.assertRaises(ValueError):
            greenhouse.search_board('company', 'Company', self.searches)
        get.return_value.raise_for_status.side_effect = RuntimeError('HTTP 403')
        with self.assertRaisesRegex(RuntimeError, 'HTTP 403'):
            greenhouse.search_board('company', 'Company', self.searches)

    @patch('job_agent.scrapers.greenhouse.requests.get')
    def test_invalid_token_never_requests(self, get):
        with self.assertRaises(ValueError):
            greenhouse.search_board('../../private', 'Company', self.searches)
        get.assert_not_called()


if __name__ == '__main__':
    unittest.main()
