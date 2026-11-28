"""Safe read-only CLI for post-checkpoint GitHub token verification."""

import argparse
import sys
from urllib.parse import quote

from gitnexus.integrations.github.client import GitHubClient, GitHubClientError


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify GITHUB_TOKEN with read-only account and repository requests."
    )
    parser.add_argument("owner", help="Expected repository owner")
    parser.add_argument("repo", help="Expected repository name")
    args = parser.parse_args()

    try:
        with GitHubClient.from_environment() as client:
            user = client.get_authenticated_user()
            repository = client.get_json(
                f"repos/{quote(args.owner, safe='')}/{quote(args.repo, safe='')}"
            )
    except GitHubClientError as error:
        print(f"GitHub verification failed: {error}", file=sys.stderr)
        return 1

    if not isinstance(repository, dict) or not isinstance(repository.get("full_name"), str):
        print("GitHub verification failed: unexpected repository response", file=sys.stderr)
        return 1

    print(
        f"Authenticated as @{user['login']}; repository access confirmed: "
        f"{repository['full_name']} (private={bool(repository.get('private'))})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
