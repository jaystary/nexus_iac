# A data-loss guard, so checked offline: a read that returns too little never drops a listed Stream's groups.
variables {
  label_prefix = "ws.example.org"
}

run "empty_read_keeps_listed" {
  command = plan
  variables {
    listed     = ["alpha", "probe"]
    namespaces = []
  }
  assert {
    condition     = output.streams == toset(["alpha", "probe"])
    error_message = "An empty read keeps every listed Stream, so no group of one is destroyed."
  }
}

run "declared_only_adds" {
  command = plan
  variables {
    listed     = ["alpha"]
    namespaces = [{ metadata = { name = "stream-beta", labels = { "ws.example.org/stream" = "beta" } } }]
  }
  assert {
    condition     = output.streams == toset(["alpha", "beta"])
    error_message = "A Stream declared only by pull request is added to the listed ones."
  }
}

run "overlap_same_keys" {
  command = plan
  variables {
    listed     = ["alpha"]
    namespaces = [{ metadata = { name = "stream-alpha", labels = { "ws.example.org/stream" = "alpha" } } }]
  }
  assert {
    condition     = output.streams == toset(["alpha"])
    error_message = "A listed Stream with its namespace gives the same one name, so the same resource keys."
  }
}

run "foreign_namespaces_dropped" {
  command = plan
  variables {
    namespaces = [
      { metadata = { name = "other", labels = { "ws.example.org/stream" = "gamma" } } },
      { metadata = { name = "stream-", labels = { "ws.example.org/stream" = "" } } },
      { metadata = { name = "stream-Delta_1", labels = { "ws.example.org/stream" = "Delta_1" } } },
      { metadata = { name = "stream-epsilon", labels = {} } },
      { metadata = { name = "stream-zeta", labels = { "ws.example.org/stream" = "zeta" } } },
    ]
  }
  assert {
    condition     = output.streams == toset(["zeta"])
    error_message = "A name other than stream-<label>, an empty label, a label outside the name rule or no label is no Stream; the others stay."
  }
}
