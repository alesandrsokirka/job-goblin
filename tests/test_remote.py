import unittest
from job_agent.remote import confirmed_remote, remote_required
from job_agent.scrapers.greenhouse import location_matches


class RemoteTests(unittest.TestCase):
    def test_explicit_remote_and_unknown_locations(self):
        for location in ['Remote - United States', 'US Remote', 'Remote (U.S.)']:
            self.assertTrue(confirmed_remote({'location': location}))
        for location in ['Seattle, WA', 'United States', 'Hybrid - Seattle', 'Remote / On-site']:
            self.assertFalse(confirmed_remote({'location': location}), location)

    def test_description_must_describe_remote_employment(self):
        for description in ['This position is fully remote.', 'This is a 100% remote job.', 'A remote position based in the US.']:
            self.assertTrue(confirmed_remote({'location': 'United States', 'description': description}))
        for description in ['Work with remote servers.', 'Support remote teams.', 'Use a remote database.']:
            self.assertFalse(confirmed_remote({'description': description}))

    def test_conflicting_office_requirements_override_label(self):
        for description in ['This is not a remote position.', 'A hybrid role.', 'You must work in the office three days per week.', 'On-site attendance is required.']:
            self.assertFalse(confirmed_remote({'location': 'Remote (US)', 'description': description}), description)

    def test_employer_feeds_cannot_accept_country_or_city_alone(self):
        searches = [{'location': 'United States', 'remote_only': True}]
        self.assertFalse(location_matches('United States', searches))
        self.assertFalse(location_matches('Seattle, WA', searches))
        self.assertFalse(location_matches('Remote - UK', searches))
        self.assertTrue(location_matches('Remote - United States', searches))
        self.assertTrue(location_matches('United States', searches, 'This role is fully remote.'))

    def test_profile_or_all_searches_can_require_remote(self):
        self.assertTrue(remote_required({}, {'requirements': {'needs_remote': True}}))
        self.assertTrue(remote_required({'searches': [{'remote_only': True}]}))
        self.assertFalse(remote_required({'searches': []}))
