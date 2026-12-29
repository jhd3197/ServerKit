import os
import subprocess
import json
import hmac
import hashlib
import logging
import secrets
import shutil
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from pathlib import Path

from app import paths
from app.utils.config_store import load_json_config, save_json_config
from app.utils.secret_files import tighten
from app.utils.system import run_checked
from app.services import git_credentials
from app.utils.git_security import (
    checkout_argv,
    git_argv,
    git_env,
    login_args,
    login_env,
    outside_link,
    split_url_credentials,
    validate_clone_path,
    validate_ref_name,
    validate_repo_url,
    without_url_credentials,
)


logger = logging.getLogger(__name__)


class GitService:
    """Service for Git deployment and webhooks."""

    CONFIG_DIR = paths.SERVERKIT_CONFIG_DIR
    DEPLOY_CONFIG = os.path.join(CONFIG_DIR, 'deployments.json')
    DEPLOY_LOG = os.path.join(paths.SERVERKIT_LOG_DIR, 'deployments.log')

    @classmethod
    def get_config(cls) -> Dict:
        """Get deployment configuration."""
        tighten(cls.DEPLOY_CONFIG)
        return load_json_config(cls.DEPLOY_CONFIG, {
            'apps': {},  # app_id -> deployment config
            'webhook_secret': cls._generate_secret()
        })

    @classmethod
    def save_config(cls, config: Dict) -> Dict:
        """Save deployment configuration."""
        result = save_json_config(cls.DEPLOY_CONFIG, config)
        # Webhook tokens and deploy scripts. The saver keeps the file's mode.
        tighten(cls.DEPLOY_CONFIG)
        return result

    @staticmethod
    def _generate_secret() -> str:
        """Generate a random webhook secret."""
        return secrets.token_hex(32)

    @classmethod
    def get_app_config(cls, app_id: int) -> Optional[Dict]:
        """Get deployment config for an app."""
        config = cls.get_config()
        return config.get('apps', {}).get(str(app_id))

    @classmethod
    def configure_deployment(cls, app_id: int, app_path: str,
                            repo_url: str, branch: str = 'main',
                            auto_deploy: bool = True,
                            pre_deploy_script: str = None,
                            post_deploy_script: str = None) -> Dict:
        """Configure Git deployment for an application.

        Saving an app that is already configured (e.g. toggling auto-deploy)
        keeps its webhook token and deploy history: a new token would silently
        break every webhook URL already registered with the Git provider.
        Disconnecting removes the config, so reconnecting gets a fresh token.
        """
        # Previews clone from this URL, so a token in it has to stay usable.
        public_url, login = split_url_credentials(repo_url)
        if login and git_credentials.remember(app_path, public_url, login):
            repo_url = public_url

        config = cls.get_config()
        existing = config.get('apps', {}).get(str(app_id)) or {}

        app_config = {
            **existing,
            'app_id': app_id,
            'app_path': app_path,
            'repo_url': repo_url,
            'branch': branch,
            'auto_deploy': auto_deploy,
            'pre_deploy_script': pre_deploy_script,
            'post_deploy_script': post_deploy_script,
            'webhook_token': existing.get('webhook_token') or cls._generate_secret()[:16],
            'created_at': existing.get('created_at') or datetime.now().isoformat(),
            'last_deploy': existing.get('last_deploy'),
            'deploy_count': existing.get('deploy_count', 0),
        }

        config.setdefault('apps', {})[str(app_id)] = app_config
        result = cls.save_config(config)

        if result.get('success'):
            return {
                'success': True,
                'config': app_config,
                'webhook_url': f'/api/v1/deploy/webhook/{app_id}/{app_config["webhook_token"]}'
            }
        return result

    @classmethod
    def remove_deployment(cls, app_id: int) -> Dict:
        """Remove deployment configuration for an app."""
        config = cls.get_config()

        if str(app_id) not in config.get('apps', {}):
            return {'success': False, 'error': 'Deployment not configured'}

        del config['apps'][str(app_id)]
        return cls.save_config(config)

    @staticmethod
    def _git_out(app_path, *args, timeout=None):
        """stdout of a read-only ``git -C <app_path> <args>``, or ``None``.

        ``None`` means the command did not succeed — not "empty output".
        ``get_commit_info`` alone had five copies of
        ``subprocess.run(...); x = result.stdout.strip() if result.returncode
        == 0 else None``, which is this function written out by hand each time.
        """
        result = run_checked(checkout_argv(app_path, *args), timeout=timeout, env=git_env())
        return result['output'].strip() if result['success'] else None

    @staticmethod
    def _others_can_change(app_path: str) -> bool:
        """Whether somebody who is not an admin can change the app in this
        checkout. Yes when that cannot be told."""
        try:
            from app.models.application import Application
            from app.services.compose_access_service import ComposeAccessService
            root = os.path.realpath(app_path)
            apps = [app for app in Application.query_active().filter(
                        Application.root_path.isnot(None), Application.server_id.is_(None))
                    if os.path.realpath(app.root_path) == root]
            return not apps or any(ComposeAccessService.others_can_change(app) for app in apps)
        except Exception as exc:  # noqa: BLE001 - the safe answer, not an error
            logger.debug('could not tell who can change %s: %s', app_path, exc)
            return True

    @staticmethod
    def _requested_by_admin() -> bool:
        """Whether an admin is making the current request; no for a job."""
        try:
            from app.middleware.rbac import get_current_user
            user = get_current_user()
            return bool(user and user.is_admin)
        except Exception:  # noqa: BLE001 - no request, or nobody signed in
            return False

    @classmethod
    def checked_revision(cls, app_path: str, revision: str,
                         check_links: Optional[bool] = None) -> Tuple[str, Optional[str]]:
        """``(what to check out, why not)`` for moving a checkout to *revision*.

        Docker follows a link when it mounts a folder of the checkout, and so
        does every reader in the panel, as root. So where somebody who is not
        an admin can change the app, a commit with a link that leads out of the
        checkout is refused before it is written to disk. The answer is the
        commit that was read: a branch can move between the two steps.
        """
        if check_links is None:
            check_links = cls._others_can_change(app_path)
        if not check_links:
            return revision, None
        try:
            commit = cls._git_out(app_path, 'rev-parse', '--verify', f'{revision}^{{commit}}')
            link = outside_link(app_path, commit or revision)
        except ValueError as exc:
            return revision, f'Could not read the commit: {exc}'
        if link:
            shown = ''.join(c if c.isprintable() else '?' for c in link)
            return revision, (f'The repository has a link that leads out of its folder: {shown}. '
                              'Remove it from the repository and deploy again.')
        return commit or revision, None

    @classmethod
    def clone_repository(cls, app_path: str, repo_url: str, branch: str = 'main',
                         remember_login: bool = True,
                         check_links: Optional[bool] = None) -> Dict:
        """Clone a Git repository.

        A token in *repo_url* is used for this clone and never written to the
        checkout. It is stored for later pulls unless *remember_login* is off,
        which is for a clone that is thrown away.

        *check_links* refuses a commit with a link out of the checkout (see
        checked_revision). Left out, it is on unless an admin is asking: the
        app this clone is for usually does not exist yet.
        """
        if check_links is None:
            check_links = not cls._requested_by_admin()
        # GHSA-8vx6-432p-h62q: repo_url and app_path are user-controlled on
        # several routes. Validate both and terminate options with '--' — the
        # terminator is load-bearing: protocol pinning alone does not stop
        # option injection such as app_path='--upload-pack=<cmd>'.
        url_error = validate_repo_url(repo_url)
        if url_error:
            return {'success': False, 'error': url_error}
        path_error = validate_clone_path(app_path)
        if path_error:
            return {'success': False, 'error': path_error}
        ref_error = validate_ref_name(branch, 'branch')
        if ref_error:
            return {'success': False, 'error': ref_error}

        try:
            # Remove existing directory if exists
            if os.path.exists(app_path):
                return {'success': False, 'error': 'Directory already exists'}

            public_url, login = split_url_credentials(repo_url)
            cmd = git_argv(*login_args(public_url, login), 'clone')
            if check_links:
                cmd.append('--no-checkout')
            if branch:
                cmd.extend(['--branch', branch, '--single-branch'])
            cmd.extend(['--', public_url, app_path])
            result = run_checked(cmd, timeout=300, env=login_env(login))

            if result['success'] and check_links:
                commit, refused = cls.checked_revision(app_path, 'HEAD', check_links=True)
                if not refused:
                    result = run_checked(checkout_argv(app_path, 'reset', '--hard', commit),
                                         timeout=300, env=git_env())
                    refused = result['error']
                if refused:
                    shutil.rmtree(app_path, ignore_errors=True)
                    return {'success': False, 'error': refused, 'refused': True}

            if result['success']:
                if remember_login:
                    git_credentials.remember(app_path, public_url, login)
                return {
                    'success': True,
                    'message': f'Repository cloned to {app_path}',
                    'path': app_path
                }
            return {'success': False, 'error': result['error']}

        except subprocess.TimeoutExpired:
            return {'success': False, 'error': 'Clone operation timed out'}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    @classmethod
    def pull_changes(cls, app_path: str, branch: str = None) -> Dict:
        """Pull latest changes from remote."""
        if not os.path.exists(os.path.join(app_path, '.git')):
            return {'success': False, 'error': 'Not a Git repository'}

        ref_error = validate_ref_name(branch, 'branch')
        if ref_error:
            return {'success': False, 'error': ref_error}

        try:
            # Get current branch if not specified
            if not branch:
                branch = cls._git_out(app_path, 'rev-parse', '--abbrev-ref', 'HEAD') or 'main'

            # Fetch that branch by explicit refspec: imports clone with
            # --single-branch, so `fetch --all` never brought in a branch the
            # app was switched to later, and the reset below failed.
            fetch_cmd, fetch_env = git_credentials.remote_command(
                app_path, 'fetch', '--no-recurse-submodules', 'origin',
                f'+refs/heads/{branch}:refs/remotes/origin/{branch}')
            fetched = run_checked(fetch_cmd, timeout=60, env=fetch_env)
            if not fetched['success']:
                return {'success': False, 'error': fetched['error'] or f'Could not fetch {branch}'}

            # Reset to remote branch (force pull)
            commit, refused = cls.checked_revision(app_path, f'origin/{branch}')
            if refused:
                return {'success': False, 'error': refused}
            reset_cmd = checkout_argv(app_path, 'reset', '--hard', commit)
            result = run_checked(reset_cmd, timeout=60, env=git_env())

            if result['success']:
                # Get new commit info
                commit_info = cls.get_commit_info(app_path)
                return {
                    'success': True,
                    'message': 'Changes pulled successfully',
                    'commit': commit_info
                }
            return {'success': False, 'error': result['error']}

        except subprocess.TimeoutExpired:
            return {'success': False, 'error': 'Pull operation timed out'}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    @classmethod
    def get_commit_info(cls, app_path: str) -> Optional[Dict]:
        """Get current commit information."""
        if not os.path.exists(os.path.join(app_path, '.git')):
            return None

        try:
            commit_hash = cls._git_out(app_path, 'rev-parse', 'HEAD')
            commit_message = cls._git_out(app_path, 'log', '-1', '--pretty=%B')
            author = cls._git_out(app_path, 'log', '-1', '--pretty=%an <%ae>')
            timestamp = cls._git_out(app_path, 'log', '-1', '--pretty=%ci')
            branch = cls._git_out(app_path, 'rev-parse', '--abbrev-ref', 'HEAD')

            return {
                'hash': commit_hash,
                'short_hash': commit_hash[:7] if commit_hash else None,
                'message': commit_message,
                'author': author,
                'timestamp': timestamp,
                'branch': branch
            }

        except Exception:
            return None

    @classmethod
    def deploy(cls, app_id: int, force: bool = False, trigger: str = 'manual') -> Dict:
        """Deploy an application from Git."""
        app_config = cls.get_app_config(app_id)
        if not app_config:
            return {'success': False, 'error': 'Deployment not configured'}

        # A Docker app's code only reaches users once its containers are
        # rebuilt, so it deploys through the same job as "Deploy latest"
        # (which pulls the configured branch itself). Pulling alone — what a
        # push webhook used to do — left the old containers serving.
        from app.models.application import Application
        app = Application.query_active().filter_by(id=app_id).first()
        if app and app.app_type == 'docker':
            # Pull now as well: a webhook re-reads serverkit.yaml right after
            # this returns and must see the new commit. The job's own pull is
            # then a no-op.
            pulled = cls.pull_changes(app_config['app_path'], app_config.get('branch', 'main'))
            if not pulled['success']:
                return {'success': False, 'error': f"Pull failed: {pulled['error']}"}
            from app.services.deployment_job_service import DeploymentJobService
            queued = DeploymentJobService.enqueue_app_deploy(app, trigger=trigger)
            if not queued.get('success'):
                return {'success': False, 'error': queued.get('error') or 'Failed to queue deployment'}
            return {'success': True, 'message': 'Deployment queued', 'deploy_job_id': queued.get('job_id')}

        app_path = app_config['app_path']
        branch = app_config.get('branch', 'main')

        deploy_log = {
            'app_id': app_id,
            'started_at': datetime.now().isoformat(),
            'status': 'in_progress',
            'steps': []
        }

        try:
            # Pre-deploy script
            if app_config.get('pre_deploy_script'):
                deploy_log['steps'].append({'step': 'pre_deploy', 'status': 'running'})
                result = cls._run_script(app_config['pre_deploy_script'], app_path)
                deploy_log['steps'][-1].update({
                    'status': 'success' if result['success'] else 'failed',
                    'output': result.get('output', result.get('error'))
                })
                if not result['success']:
                    raise Exception(f"Pre-deploy script failed: {result['error']}")

            # Pull changes
            deploy_log['steps'].append({'step': 'pull', 'status': 'running'})
            pull_result = cls.pull_changes(app_path, branch)
            deploy_log['steps'][-1].update({
                'status': 'success' if pull_result['success'] else 'failed',
                'commit': pull_result.get('commit')
            })
            if not pull_result['success']:
                raise Exception(f"Pull failed: {pull_result['error']}")

            # Post-deploy script
            if app_config.get('post_deploy_script'):
                deploy_log['steps'].append({'step': 'post_deploy', 'status': 'running'})
                result = cls._run_script(app_config['post_deploy_script'], app_path)
                deploy_log['steps'][-1].update({
                    'status': 'success' if result['success'] else 'failed',
                    'output': result.get('output', result.get('error'))
                })
                if not result['success']:
                    raise Exception(f"Post-deploy script failed: {result['error']}")

            # Update config
            config = cls.get_config()
            config['apps'][str(app_id)]['last_deploy'] = datetime.now().isoformat()
            config['apps'][str(app_id)]['deploy_count'] = config['apps'][str(app_id)].get('deploy_count', 0) + 1
            cls.save_config(config)

            deploy_log['status'] = 'success'
            deploy_log['completed_at'] = datetime.now().isoformat()

            cls._log_deployment(deploy_log)

            return {
                'success': True,
                'message': 'Deployment completed successfully',
                'deploy_log': deploy_log
            }

        except Exception as e:
            deploy_log['status'] = 'failed'
            deploy_log['error'] = str(e)
            deploy_log['completed_at'] = datetime.now().isoformat()

            cls._log_deployment(deploy_log)

            return {'success': False, 'error': str(e), 'deploy_log': deploy_log}

    @classmethod
    def _run_script(cls, script: str, working_dir: str) -> Dict:
        """Run a deployment script."""
        try:
            result = run_checked(['bash', '-c', script], cwd=working_dir, timeout=300)

            return {
                'success': result['success'],
                'output': result['output'],
                'error': result['error'],
            }

        except subprocess.TimeoutExpired:
            return {'success': False, 'error': 'Script timed out'}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    @classmethod
    def webhook_token_matches(cls, app_id: int, token: str) -> bool:
        """Whether ``token`` is the one in this service's webhook URL."""
        app_config = cls.get_app_config(app_id)
        if not app_config:
            return False
        # Constant-time, and never a match when either side is missing —
        # `None != None` let a tokenless request through for a tokenless app.
        expected = app_config.get('webhook_token')
        return bool(isinstance(token, str) and isinstance(expected, str) and token and expected
                    and hmac.compare_digest(token.encode(), expected.encode()))

    @classmethod
    def verify_webhook(cls, app_id: int, token: str,
                      signature: str = None, payload: bytes = None,
                      provider: str = 'github') -> bool:
        """Verify webhook authenticity.

        Supports GitHub, GitLab, and Bitbucket signature verification.
        """
        if not cls.webhook_token_matches(app_id, token):
            return False

        # If signature provided, verify based on provider
        if signature and payload:
            config = cls.get_config()
            secret = config.get('webhook_secret', '').encode()

            if provider == 'github':
                # GitHub: X-Hub-Signature-256 header with sha256=<hex>
                expected = 'sha256=' + hmac.new(secret, payload, hashlib.sha256).hexdigest()
                return hmac.compare_digest(signature.encode(), expected.encode())

            elif provider == 'gitlab':
                # GitLab: X-Gitlab-Token header contains the secret directly
                return hmac.compare_digest(signature.encode(), secret)

            elif provider == 'bitbucket':
                # Bitbucket: X-Hub-Signature header with sha256=<hex> (similar to GitHub)
                expected = 'sha256=' + hmac.new(secret, payload, hashlib.sha256).hexdigest()
                return hmac.compare_digest(signature.encode(), expected.encode())

        return True

    @classmethod
    def get_remote_branches(cls, app_path: str) -> Dict:
        """Get list of remote branches for a repository."""
        if not os.path.exists(os.path.join(app_path, '.git')):
            return {'success': False, 'error': 'Not a Git repository'}

        try:
            # Fetch latest from remote
            fetch_cmd, fetch_env = git_credentials.remote_command(
                app_path, 'fetch', '--no-recurse-submodules', '--all', '--prune')
            run_checked(fetch_cmd, timeout=60, env=fetch_env)

            # Get remote branches
            result = run_checked(
                checkout_argv(app_path, 'branch', '-r', '--format=%(refname:short)'),
                timeout=30, env=git_env())

            if not result['success']:
                return {'success': False, 'error': result['error']}

            branches = []
            for line in result['output'].strip().split('\n'):
                branch = line.strip()
                if branch and not branch.endswith('/HEAD'):
                    # Remove origin/ prefix
                    if branch.startswith('origin/'):
                        branch = branch[7:]
                    branches.append(branch)

            current_branch = cls._git_out(app_path, 'rev-parse', '--abbrev-ref', 'HEAD')

            return {
                'success': True,
                'branches': sorted(set(branches)),
                'current_branch': current_branch
            }

        except subprocess.TimeoutExpired:
            return {'success': False, 'error': 'Operation timed out'}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    @classmethod
    def get_remote_branches_from_url(cls, repo_url: str) -> Dict:
        """Get list of branches from a remote repository URL without cloning."""
        # GHSA-8vx6-432p-h62q: reachable by any authenticated role via
        # POST /deploy/branches. Validate the URL (blocks ext::/file:// and
        # option injection) and pin protocols regardless of host git version.
        url_error = validate_repo_url(repo_url)
        if url_error:
            return {'success': False, 'error': url_error}

        try:
            public_url, login = split_url_credentials(repo_url)
            cmd = git_argv(*login_args(public_url, login), 'ls-remote', '--heads', '--', public_url)
            result = run_checked(cmd, timeout=30, env=login_env(login))

            if not result['success']:
                return {'success': False, 'error': result['error']}

            branches = []
            for line in result['output'].strip().split('\n'):
                if line:
                    # Format: <hash>\trefs/heads/<branch>
                    parts = line.split('\t')
                    if len(parts) == 2 and parts[1].startswith('refs/heads/'):
                        branch = parts[1].replace('refs/heads/', '')
                        branches.append(branch)

            return {
                'success': True,
                'branches': sorted(branches)
            }

        except subprocess.TimeoutExpired:
            return {'success': False, 'error': 'Operation timed out'}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    @classmethod
    def handle_webhook(cls, app_id: int, payload: Dict) -> Dict:
        """Handle incoming webhook."""
        app_config = cls.get_app_config(app_id)
        if not app_config:
            return {'success': False, 'error': 'This service has no Git deployment set up'}

        if not app_config.get('auto_deploy', True):
            return {'success': False, 'error': 'Auto-deploy disabled'}

        # Check if push is to configured branch
        ref = payload.get('ref', '')
        branch = app_config.get('branch', 'main')

        if ref != f'refs/heads/{branch}':
            return {
                'success': True,
                'message': f'Ignoring push to {ref}, configured branch is {branch}'
            }

        # Emit a panel event so Automations (tramo) workflows can trigger on a
        # git push through the events bridge (ported from the
        # retired Workflow Builder's 'git_push').
        try:
            from app.services.event_service import EventService
            EventService.emit('git.push', {
                'event': 'git.push',
                'app_id': app_id,
                'branch': branch,
                'ref': ref,
            })
        except Exception:
            pass

        # Trigger deployment
        result = cls.deploy(app_id, trigger='webhook')

        # Push-to-reconfigure: re-read serverkit.yaml at the new commit and
        # reconcile. Best-effort — never affects the deploy result.
        try:
            from app.services.manifest_sync_service import ManifestSyncService
            commit = (payload.get('after')
                      or (payload.get('head_commit') or {}).get('id'))
            manifest_sync = ManifestSyncService.resync_for_app(app_id, commit=commit,
                                                               trigger='webhook')
            if isinstance(result, dict):
                result['manifest_sync'] = manifest_sync
        except Exception:
            pass

        return result

    @classmethod
    def _log_deployment(cls, deploy_log: Dict) -> None:
        """Log deployment to file."""
        try:
            log_dir = os.path.dirname(cls.DEPLOY_LOG)
            os.makedirs(log_dir, exist_ok=True)

            with open(cls.DEPLOY_LOG, 'a') as f:
                f.write(json.dumps(deploy_log) + '\n')
        except Exception:
            pass

    @classmethod
    def get_deployment_history(cls, app_id: int = None, limit: int = 50) -> List[Dict]:
        """Get deployment history."""
        history = []

        if not os.path.exists(cls.DEPLOY_LOG):
            return history

        try:
            with open(cls.DEPLOY_LOG, 'r') as f:
                lines = f.readlines()

            for line in reversed(lines[-limit * 2:]):  # Read more than needed for filtering
                try:
                    entry = json.loads(line.strip())
                    if app_id is None or entry.get('app_id') == app_id:
                        # The log keeps the server's local time with no offset,
                        # which a browser would read as its own.
                        if entry.get('started_at'):
                            entry['timestamp'] = datetime.fromisoformat(
                                entry['started_at']).astimezone().isoformat()
                        history.append(entry)
                        if len(history) >= limit:
                            break
                except json.JSONDecodeError:
                    pass

        except Exception:
            pass

        return history

    @classmethod
    def get_git_status(cls, app_path: str) -> Dict:
        """Get Git status for a repository."""
        if not os.path.exists(os.path.join(app_path, '.git')):
            return {'error': 'Not a Git repository'}

        try:
            # Status
            porcelain = cls._git_out(app_path, 'status', '--porcelain') or ''
            changes = porcelain.split('\n') if porcelain else []

            # Remote URL, after moving a token an older clone left in it.
            git_credentials.clean_origin(app_path)
            remote_url = cls._git_out(app_path, 'remote', 'get-url', 'origin')
            if remote_url:
                remote_url = without_url_credentials(remote_url)

            # Behind/ahead of remote
            counts = cls._git_out(app_path, 'rev-list', '--left-right', '--count',
                                  'HEAD...@{u}')
            if counts is not None:
                parts = counts.split()
                ahead = int(parts[0]) if len(parts) > 0 else 0
                behind = int(parts[1]) if len(parts) > 1 else 0
            else:
                ahead = behind = 0

            commit_info = cls.get_commit_info(app_path)

            return {
                'is_git_repo': True,
                'remote_url': remote_url,
                'branch': commit_info.get('branch') if commit_info else None,
                'commit': commit_info,
                'changes': len(changes),
                'has_uncommitted': len(changes) > 0,
                'ahead': ahead,
                'behind': behind
            }

        except Exception as e:
            return {'error': str(e)}

    WEBHOOK_LOG = os.path.join(paths.SERVERKIT_LOG_DIR, 'webhooks.log')

    @classmethod
    def log_webhook(cls, app_id: int, provider: str, headers: List, payload: bytes) -> None:
        """Log incoming webhook for debugging."""
        try:
            log_dir = os.path.dirname(cls.WEBHOOK_LOG)
            os.makedirs(log_dir, exist_ok=True)

            # Sanitize headers (remove sensitive tokens)
            safe_headers = {}
            for key, value in headers:
                if 'token' in key.lower() or 'signature' in key.lower() or 'secret' in key.lower():
                    safe_headers[key] = value[:10] + '...' if len(value) > 10 else '***'
                else:
                    safe_headers[key] = value

            log_entry = {
                'timestamp': datetime.now().isoformat(),
                'app_id': app_id,
                'provider': provider,
                'headers': safe_headers,
                'payload_size': len(payload),
                'payload_preview': payload[:500].decode('utf-8', errors='replace') if payload else None
            }

            with open(cls.WEBHOOK_LOG, 'a') as f:
                f.write(json.dumps(log_entry) + '\n')

        except Exception:
            pass

    @classmethod
    def get_webhook_logs(cls, app_id: int = None, limit: int = 50) -> List[Dict]:
        """Get webhook logs for debugging."""
        logs = []

        if not os.path.exists(cls.WEBHOOK_LOG):
            return logs

        try:
            with open(cls.WEBHOOK_LOG, 'r') as f:
                lines = f.readlines()

            for line in reversed(lines[-limit * 2:]):
                try:
                    entry = json.loads(line.strip())
                    if app_id is None or entry.get('app_id') == app_id:
                        logs.append(entry)
                        if len(logs) >= limit:
                            break
                except json.JSONDecodeError:
                    pass

        except Exception:
            pass

        return logs

    # ------------------------------------------------------------------
    # The Gitea self-host half (install/lifecycle/config + repo browsing
    # via GiteaAPIService) moved to the serverkit-git extension.
    # Everything above IS the deploy pipeline and stays core:
    # apps.py / buildpacks.py / deploy.py / deployment_service.py /
    # manifest_apply_service.py import it, extension installed or not.
    # NginxService.create/remove/get_gitea_config remain core helpers the
    # extension calls (the WP two-speed seam shape).
    # ------------------------------------------------------------------
