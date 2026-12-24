# A GitHub Actions runner with the tools Cadence's checks need (see README.md). The runner updates itself after it
# connects, so RUNNER_VERSION only has to be recent enough for GitHub to accept it.
FROM ubuntu:24.04

ARG TARGETARCH
ARG RUNNER_VERSION=2.339.1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl ffmpeg git jq openssh-client python3 rsync sqlite3 tzdata unzip xz-utils zstd \
 && rm -rf /var/lib/apt/lists/*

# only the client: the daemon it talks to is the `docker` service in compose.yaml
COPY --from=docker:29-cli /usr/local/bin/docker /usr/local/bin/
COPY --from=docker:29-cli /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins

# group 123 owns the shared Docker socket (dockerd --group in compose.yaml)
RUN groupadd -g 123 docker && useradd -m -u 1001 -G docker runner

WORKDIR /home/runner
RUN curl -fsSL "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-$([ "$TARGETARCH" = arm64 ] && echo arm64 || echo x64)-${RUNNER_VERSION}.tar.gz" | tar xz \
 && ./bin/installdependencies.sh && rm -rf /var/lib/apt/lists/* \
 && mkdir -p _work /state /opt/hostedtoolcache && chown -R runner:runner /home/runner /state /opt/hostedtoolcache && chmod 700 /state

# setup-python's builds look for their own libpython at this exact path, so any other one breaks a test that runs Python
# with a clean environment
ENV AGENT_TOOLSDIRECTORY=/opt/hostedtoolcache

COPY --chmod=755 entrypoint.sh /usr/local/bin/entrypoint
USER runner
ENTRYPOINT ["entrypoint"]
