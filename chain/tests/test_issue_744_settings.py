"""#744: the [gateway] settings. They say who may ask for what, which says nothing about a checkpoint."""
import unittest

import fake_github_rest  # noqa: F401 - puts chain/ on the path


def loaded(**settings):
    import config
    cfg = config.Cfg()
    cfg.load(settings, env={}, near=config.UNSET, fallback=config.UNSET, folder=config.UNSET)
    return cfg


class GatewaySettings(unittest.TestCase):
    def test_they_leave_saved_work_usable(self):
        from shared_steps import checkpoint_config_version
        manifest = {"settings": {"repo": {"slug": "a/b"}}, "workflow": {}}
        served = {"settings": {**manifest["settings"], "gateway": {"repos": ["a/c"], "labels": ["bug"]}}, "workflow": {}}
        self.assertEqual(checkpoint_config_version(manifest), checkpoint_config_version(served))

    def test_the_project_s_own_repository_comes_first_and_the_labels_that_hold_work_back_are_allowed(self):
        cfg = loaded(repo={"slug": "a/b"}, labels={"blocked": ["wontfix"]}, gateway={"repos": ["a/c", "a/b"], "labels": ["bug"]})
        self.assertEqual((cfg.gateway_repos, cfg.gateway_labels), (("a/b", "a/c"), ("wontfix", "bug")))
        self.assertEqual((loaded().gateway_repos, loaded().gateway_labels), ((), ()))

    def test_a_wrong_value_is_named(self):
        for wrong, named in (([], "table"), ({"repos": "a/b"}, "repos"), ({"repos": ["b"]}, "repos"), ({"repos": ["a/b\n"]}, "repos"),
                             ({"labels": "bug"}, "labels"), ({"labels": [" "]}, "labels")):
            with self.assertRaisesRegex(SystemExit, named):
                loaded(gateway=wrong)


if __name__ == "__main__":
    unittest.main()
