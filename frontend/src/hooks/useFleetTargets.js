import api from '../services/api';
import { serverTargets } from '../utils/serverTargets';
import { useServerQuery } from './useServerQuery';

export function useFleetTargets(enabled) {
    const query = useServerQuery(
        ['servers', 'targets'],
        async () => serverTargets(await api.getServers()),
        { enabled, refetchInterval: 15_000 },
    );
    return {
        servers: query.isError ? [] : query.data ?? [],
        loading: query.isLoading,
        error: query.error,
        retry: () => query.refetch().catch(() => { /* the query exposes the error */ }),
    };
}
