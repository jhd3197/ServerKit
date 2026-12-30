import { useCallback, useState } from 'react';

/**
 * Ask for the current password when the server wants it before a change that
 * adds a way to sign in (a new email, an API key, two-factor).
 *
 *   const { withReauth, reauthPrompt } = useReauth();
 *   const result = await withReauth((auth) => api.createApiKey({ ...data, ...auth }));
 *   if (!result) return;                                  // the prompt was closed
 *   ...
 *   {reauthPrompt && <ReauthModal {...reauthPrompt} />}
 */
export function useReauth() {
    const [pending, setPending] = useState(null);

    const withReauth = useCallback(async (action) => {
        try {
            return await action({});
        } catch (err) {
            if (err.code !== 'auth.password_required') throw err;
            return new Promise((resolve, reject) => setPending({ action, resolve, reject }));
        }
    }, []);

    if (!pending) return { withReauth, reauthPrompt: null };

    const settle = (finish) => {
        setPending(null);
        finish();
    };

    return {
        withReauth,
        reauthPrompt: {
            onSubmit: async (password) => {
                try {
                    const result = await pending.action({ current_password: password });
                    settle(() => pending.resolve(result));
                } catch (err) {
                    // The prompt stays open for another try; anything else
                    // belongs to the form that asked.
                    if (err.code === 'auth.password_wrong') throw err;
                    settle(() => pending.reject(err));
                }
            },
            onCancel: () => settle(() => pending.resolve(null)),
        },
    };
}

export default useReauth;
