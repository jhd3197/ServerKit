import { useAuth } from '../contexts/useAuth.js';
import { useWorkspace } from '../contexts/useWorkspace.js';
import { setupProgressKey } from '../utils/setupProgress';

export function useSetupProgressKey() {
    const { user } = useAuth();
    const { activeWorkspaceId } = useWorkspace();
    return setupProgressKey(user?.id, activeWorkspaceId);
}
