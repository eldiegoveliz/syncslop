## Publishing Syncslop

Publish each new stable version as the GitHub Latest release once its artifacts pass release verification. Push the matching release commit to the default branch and tag it. Apply the same rule to manual releases when GitHub Actions is disabled. After publishing, verify that the repository's releases/latest endpoint returns the new tag. Keep preview builds in the prerelease channel.
