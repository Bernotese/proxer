/**
 * Example answers of the hub routes, in the shapes of docs/hub.md. For tests and for developing the UI without a
 * backend; the app itself never imports this file.
 */
import type { HubCatalog, HubImageDetail, HubModule, HubPreview, HubUpdates, Module, StepInfo } from '../types'

export const INDEX_URL = 'https://raw.githubusercontent.com/Bernotese/proxer-hub/gh-pages/index.json'

const hubModule = (id: string, name: string, category: string, description: string, more: Partial<HubModule> = {}): HubModule => ({
  id, name, description, category, icon: '', homepage: '', os: ['ubuntu', 'debian'], requires: [], conflicts: [],
  latest: '1.0.0', versions: ['1.0.0'], min_proxer: '0.13.0', compatible: true, source: INDEX_URL, installed: null, update: null, ...more,
})

export const catalog: HubCatalog = {
  sources: [{ url: INDEX_URL, name: 'Proxer Hub', ok: true, error: '', fetched_at: 1766230000, bundled: false }],
  modules: [
    hubModule('docker', 'Docker', 'Containers', 'Docker Engine and the compose plugin from the official Docker repository, with log rotation.',
      { icon: 'box', homepage: 'https://docs.docker.com/engine/install/', latest: '1.1.0', versions: ['1.1.0', '1.0.0'], installed: { version: '1.0.0', state: 'hub' }, update: '1.1.0' }),
    hubModule('compose-app', 'Compose app', 'Containers', 'One docker compose stack from a compose file, with its environment.', { requires: ['docker'] }),
    hubModule('nginx', 'Nginx', 'Web', 'Nginx as a web server or reverse proxy, one site per entry.',
      { latest: '1.2.0', versions: ['1.2.0', '1.1.0', '1.0.0'], installed: { version: '1.1.0', state: 'modified' }, update: '1.2.0' }),
    hubModule('caddy', 'Caddy', 'Web', 'Caddy with automatic HTTPS.', { conflicts: ['nginx'] }),
    hubModule('timezone', 'Timezone', 'System', 'Sets the time zone.', { installed: { version: '1.0.0', state: 'hub' } }),
    hubModule('apt', 'APT packages', 'System', 'Installs a list of packages.', { installed: { version: '1.0.0', state: 'hub' } }),
    hubModule('disks', 'Data disks', 'System', 'Formats and mounts the data disks of a machine.'),
    hubModule('ssh-hardening', 'SSH hardening', 'Security', 'Key-only logins, no root password.'),
    hubModule('wireguard', 'WireGuard', 'Network', 'A WireGuard tunnel with its peers.', { min_proxer: '0.20.0', compatible: false }),
    hubModule('motd', 'Message of the day', 'System', 'A greeting at login.', { installed: { version: '3.0.0', state: 'own' } }),
  ],
  images: [
    { id: 'ubuntu-24.04', name: 'Ubuntu 24.04 LTS (Noble)', description: 'The official Ubuntu Server cloud image, amd64.', os: 'ubuntu', version: '1.1.0',
      min_proxer: '0.13.0', compatible: true, source: INDEX_URL, installed: { version: '1.0.0', state: 'hub' }, update: '1.1.0',
      image: { id: 'ubuntu-24.04', name: 'Ubuntu 24.04 LTS (Noble)', description: 'The official Ubuntu Server cloud image, amd64.', os: 'ubuntu',
        url: 'https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img',
        checksum_url: 'https://cloud-images.ubuntu.com/noble/current/SHA256SUMS', packages: ['qemu-guest-agent'], upgrade: true } },
    { id: 'debian-13', name: 'Debian 13 (Trixie)', description: 'The official Debian cloud image, amd64.', os: 'debian', version: '1.0.0',
      min_proxer: '0.13.0', compatible: true, source: INDEX_URL, installed: null, update: null,
      image: { id: 'debian-13', name: 'Debian 13 (Trixie)', description: 'The official Debian cloud image, amd64.', os: 'debian',
        url: 'https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2',
        checksum_url: 'https://cloud.debian.org/images/cloud/trixie/latest/SHA512SUMS', packages: ['qemu-guest-agent'], upgrade: true } },
  ],
  sets: [
    { id: 'base', name: 'Base setup', description: 'What every machine should have.', modules: ['disks', 'timezone', 'apt', 'ssh-hardening'], images: [],
      missing: ['disks', 'ssh-hardening'] },
    { id: 'web', name: 'Web server', description: 'Nginx with Docker behind it.', modules: ['docker', 'nginx'], images: ['debian-13'], missing: ['debian-13'] },
  ],
  updates: 3,
}

/** The catalog of a workspace that has nothing yet. */
export const emptyCatalog: HubCatalog = {
  ...catalog,
  modules: catalog.modules.map((m) => ({ ...m, installed: null, update: null })),
  images: catalog.images.map((i) => ({ ...i, installed: null, update: null })),
  sets: catalog.sets.map((s) => ({ ...s, missing: [...s.modules, ...s.images] })),
  updates: 0,
}

export const updates: HubUpdates = {
  checked_at: 1766230000,
  modules: [
    { id: 'docker', name: 'Docker', installed: '1.0.0', latest: '1.1.0', state: 'hub' },
    { id: 'nginx', name: 'Nginx', installed: '1.1.0', latest: '1.2.0', state: 'modified' },
  ],
  images: [{ id: 'ubuntu-24.04', name: 'Ubuntu 24.04 LTS (Noble)', installed: '1.0.0', latest: '1.1.0', state: 'hub' }],
}

const step = (label: string, kind: string, main = '', more: Partial<StepInfo> = {}): StepInfo =>
  ({ label, kind, main, when: '', loop: false, notify: [], register: '', guarded: true, ...more })

const DOCKER_DIFF = `--- modules/docker/module.yaml
+++ docker 1.1.0/module.yaml
@@ -1,6 +1,6 @@
 id: docker
 name: Docker
-version: 1.0.0
+version: 1.1.0
 min_proxer: 0.13.0
 category: Containers
@@ -24,3 +24,7 @@
     packages: [docker-ce, docker-ce-cli, containerd.io, docker-compose-plugin]
+  - name: Log rotation
+    template:
+      src: daemon.json.j2
+      dest: /etc/docker/daemon.json
+    notify: [restart docker]
`

/** GET /api/hub/modules/docker: the update of an unchanged hub module. */
export const dockerPreview: HubPreview = {
  id: 'docker', version: '1.1.0', source: INDEX_URL,
  module: {
    id: 'docker', name: 'Docker', description: 'Docker Engine and the compose plugin from the official Docker repository, with log rotation.', notes: '',
    category: 'Containers', icon: 'box', homepage: 'https://docs.docker.com/engine/install/', version: '1.1.0', min_proxer: '0.13.0', os: ['ubuntu', 'debian'],
    requires: [], conflicts: [], order: 30, ports: [],
    inputs: { log_max_size: { type: 'string', label: 'Log size', help: '', default: '10m', required: false, options: [] } },
    steps: ['Docker repository', 'Packages', 'Log rotation', 'Add users to the docker group'],
    step_info: [
      step('Docker repository', 'apt_repo', 'https://download.docker.com/linux/ubuntu'),
      step('Packages', 'package', 'docker-ce, docker-ce-cli, containerd.io, docker-compose-plugin'),
      step('Log rotation', 'template', '/etc/docker/daemon.json', { notify: ['restart docker'] }),
      step('Add users to the docker group', 'command', 'usermod -aG docker {{ item | quote }}', { loop: true }),
    ],
    handlers: { 'restart docker': step('Restart Docker', 'service', 'docker') },
  },
  commands: ['usermod -aG docker {{ item | quote }}', 'id -nG {{ item | quote }} | grep -qw docker'],
  files: [
    { path: 'module.yaml', status: 'changed', diff: DOCKER_DIFF },
    { path: 'templates/daemon.json.j2', status: 'added', diff: '--- /dev/null\n+++ docker 1.1.0/templates/daemon.json.j2\n@@ -0,0 +1,3 @@\n+{\n+  "log-opts": {"max-size": "{{ inputs.log_max_size }}"}\n+}\n' },
    { path: 'README.md', status: 'same', diff: '' },
  ],
  requires_missing: [],
  installed: { version: '1.0.0', state: 'hub' },
}

/** A module that is not installed and needs one that is not there either. */
export const composePreview: HubPreview = {
  ...dockerPreview, id: 'compose-app', version: '1.0.0',
  module: { ...dockerPreview.module, id: 'compose-app', name: 'Compose app', description: 'One docker compose stack from a compose file, with its environment.', version: '1.0.0',
    requires: ['docker'], inputs: {}, handlers: {},
    effects: [{ kind: 'folder', name: '/opt/stacks/‹Stack name›', does: 'created', when: '', steps: [1] }, { kind: 'container', name: 'Start the stack', does: 'runs with Docker Compose', when: '', steps: [2] }],
    step_info: [step('Stack folder', 'directory', '/opt/stacks/{{ inputs.name }}'), step('Start the stack', 'command', 'docker compose up -d')] },
  commands: ['docker compose up -d'],
  files: [{ path: 'module.yaml', status: 'added', diff: '--- /dev/null\n+++ compose-app 1.0.0/module.yaml\n@@ -0,0 +1,2 @@\n+id: compose-app\n+version: 1.0.0\n' }],
  requires_missing: ['docker'],
  installed: null,
}

/** The update of a module that was changed in the workspace. */
export const nginxPreview: HubPreview = {
  ...dockerPreview, id: 'nginx', version: '1.2.0',
  module: { ...dockerPreview.module, id: 'nginx', name: 'Nginx', description: 'Nginx as a web server or reverse proxy, one site per entry.', category: 'Web', icon: '', version: '1.2.0', inputs: {}, handlers: {},
    step_info: [step('Packages', 'package', 'nginx'), step('Sites', 'template', '/etc/nginx/sites-enabled/{{ item.name }}.conf', { loop: true })] },
  commands: [],
  files: [{ path: 'templates/site.conf.j2', status: 'changed', diff: '--- modules/nginx/templates/site.conf.j2\n+++ nginx 1.2.0/templates/site.conf.j2\n@@ -3,3 +3,3 @@\n   server_name {{ item.name }};\n-  client_max_body_size 64m;\n+  client_max_body_size {{ item.max_body | default("16m") }};\n   http2 on;\n' }],
  installed: { version: '1.1.0', state: 'modified' },
}

export const ubuntuImage: HubImageDetail = {
  id: 'ubuntu-24.04', version: '1.1.0', image: catalog.images[0].image, installed: { version: '1.0.0', state: 'hub' }, update: '1.1.0',
  diff: '--- images/ubuntu-24.04.yaml\n+++ ubuntu-24.04 1.1.0\n@@ -4,3 +4,4 @@\n url: https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img\n-packages: [qemu-guest-agent]\n+packages: [qemu-guest-agent, cloud-guest-utils]\n+timezone: UTC\n',
}

/** A module of GET /api/modules with its `hub` field. */
export const workspaceModule = (id: string, name: string, hub: Module['hub'], more: Partial<Module> = {}): Module => ({
  id, name, description: `${name}.`, notes: '', category: 'System', icon: '', homepage: '', version: hub?.version ?? '1.0.0', os: [], requires: [], conflicts: [],
  order: 50, ports: [], inputs: {}, steps: [], step_info: [], handlers: {}, source: 'workspace', errors: [], used_by: [], in_baseline: false, drift_on: [],
  overrides: false, hub, ...more,
})
