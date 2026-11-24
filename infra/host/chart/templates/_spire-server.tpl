{{- /* Configuration of the SPIRE server of a Cell with spireSchluessel disk (end of vorlagen/addons/spire/grundlage.yaml): one
     text for the ConfigMap and for the hash that restarts the server. The KeyManager disk of SPIRE 1.15.4 keeps the CA and
     JWT keys in keys_path on the server's volume data (gp3, encrypted with the Cell's key). No UpstreamAuthority: the CA is self-signed per Cell, as every Cell has its own
     root and no federation (Spec 10, Root-Bindung je Cell); readers take the bundle the BundlePublisher writes. */ -}}
{{- define "cell-host.spire-server" -}}
server {
  bind_address = "0.0.0.0"
  bind_port = "8081"
  trust_domain = "{{ .Values.installation.trustDomain }}"
  data_dir = "/opt/spire/data/server"
  socket_path = "/run/spire/server/api.sock"
  log_format = "json"
  log_level = "INFO"
}

plugins {
  DataStore "sql" {
    plugin_data {
      database_type = "sqlite3"
      connection_string = "/opt/spire/data/server/datastore.sqlite3"
    }
  }
  KeyManager "disk" {
    plugin_data {
      keys_path = "/opt/spire/data/server/keys.json"
    }
  }
  NodeAttestor "k8s_psat" {
    plugin_data {
      clusters = {
        "{{ .Values.installation.name }}" = {
          service_account_allow_list = ["spire:spire-agent"]
          audience = ["spire-server"]
        }
      }
    }
  }
  BundlePublisher "k8s_configmap" {
    plugin_data {
      clusters = {
        "agent" = {
          configmap_name = "spire-bundle"
          configmap_key = "bundle.crt"
          namespace = "spire"
          format = "pem"
        }
        "broker" = {
          configmap_name = "spire-jwt-bundle"
          configmap_key = "bundle.json"
          namespace = "spire"
          format = "jwks"
        }
        "stellwerk" = {
          configmap_name = "spire-jwt-bundle"
          configmap_key = "bundle.json"
          namespace = "stellwerk"
          format = "jwks"
        }
      }
    }
  }
}
{{- end }}
