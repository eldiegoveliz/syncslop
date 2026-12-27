## Publishing Syncslop

After each completed batch of app changes, increment the release version and Android version code and publish without asking for separate release approval. Honor explicit requests to hold publication or produce a test or preview build.

Publish each new stable version as the GitHub Latest release once its artifacts pass release verification. Push the matching release commit to the default branch and tag it. Apply the same rule to manual releases when GitHub Actions is disabled. After publishing, verify that the repository's releases/latest endpoint returns the new tag. Keep preview builds in the prerelease channel.
