target "app" {
  context = "."
  dockerfile = "Dockerfile"
  cache-from = [{ type = "gha", scope = "app" }]
  cache-to   = [{ type = "gha", scope = "app", mode = "max" }]
  tags = ["app:test"]
}
