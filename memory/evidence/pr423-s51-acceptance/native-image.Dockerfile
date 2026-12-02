# Both official Node manifests were fetched anonymously from Docker Hub and
# matched their sha256 digests before this local image was built.
FROM node@sha256:0557ac14e0d45d02ed563067b82856ca5e7aa3437fa28d98d4350ea9c3d9494a AS certificates
FROM node@sha256:d649c27dae7ba0137b3cef5dd75baa422c08dc3d9e3fc0c23dfb172dc3cc6436
COPY --from=certificates /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
# copilot is the verified binary from the versioned official npm tarball.
COPY copilot /usr/local/bin/copilot
RUN chmod 0555 /usr/local/bin/copilot
USER 10001:10001
WORKDIR /state
