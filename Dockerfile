FROM golang:1.27 AS build
WORKDIR /src
COPY service/go.mod service/go.sum ./
RUN go mod download
COPY service/*.go ./
RUN CGO_ENABLED=0 go build -trimpath -o /bod .

FROM scratch
COPY --from=build /bod /bod
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["/bod"]
CMD ["serve", "--root", "/bod-data", "--listen", "0.0.0.0:8080"]
