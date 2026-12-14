from __future__ import annotations

import pytest
from promotion_path import check, main


class TestCheck:
    @pytest.mark.parametrize("head", ["feature/edgar-fetcher", "ci-pipeline", "main", "hotfix/x"])
    def test_anything_may_target_dev(self, head):
        assert check("dev", head).allowed

    def test_forks_may_target_dev(self):
        assert check("dev", "patch-1", same_repo=False).allowed

    @pytest.mark.parametrize(("base", "head"), [("prod-test", "dev"), ("main", "prod-test")])
    def test_promotion_path_allowed(self, base, head):
        assert check(base, head).allowed

    @pytest.mark.parametrize(
        ("base", "head"),
        [
            ("prod-test", "feature/x"),
            ("prod-test", "main"),
            ("main", "dev"),
            ("main", "feature/x"),
            ("main", "ci-pipeline"),
        ],
    )
    def test_skipping_a_stage_is_blocked(self, base, head):
        d = check(base, head)
        assert not d.allowed
        assert "skips a stage" in d.reason

    @pytest.mark.parametrize("base", ["prod-test", "main"])
    def test_hotfix_allowed_with_back_merge_reminder(self, base):
        d = check(base, "hotfix/cve-fix")
        assert d.allowed
        assert "back into 'dev'" in d.reason

    def test_bare_hotfix_prefix_is_not_a_hotfix(self):
        assert not check("main", "hotfix/").allowed

    @pytest.mark.parametrize(("base", "head"), [("prod-test", "dev"), ("main", "prod-test"), ("main", "hotfix/x")])
    def test_forks_blocked_from_protected_stages(self, base, head):
        d = check(base, head, same_repo=False)
        assert not d.allowed
        assert "fork" in d.reason

    def test_non_environment_base_has_no_rule(self):
        assert check("feature/a", "feature/b").allowed

    def test_error_names_expected_source(self):
        assert "'prod-test'" in check("main", "dev").reason


class TestMain:
    def env(self, base, head, head_repo="o/r", base_repo="o/r"):
        return {"BASE_REF": base, "HEAD_REF": head, "HEAD_REPO": head_repo, "BASE_REPO": base_repo}

    def test_allowed_exits_0(self, capsys):
        assert main(self.env("main", "prod-test")) == 0
        assert "follows the promotion path" in capsys.readouterr().out

    def test_blocked_exits_1_with_github_error_annotation(self, capsys):
        assert main(self.env("main", "dev")) == 1
        assert capsys.readouterr().out.startswith("::error::")

    def test_fork_detected_from_repo_names(self):
        assert main(self.env("main", "prod-test", head_repo="someone/r")) == 1

    def test_missing_variables_exit_2(self, capsys):
        assert main({"BASE_REF": "main"}) == 2
        assert "HEAD_REF" in capsys.readouterr().out
