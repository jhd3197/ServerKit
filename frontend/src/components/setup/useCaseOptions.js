import { Globe, Code, Server, GitBranch } from 'lucide-react';

export const USE_CASE_OPTIONS = [
    {
        id: 'wordpress',
        labelKey: 'app.setupStepIntent.wordpressSites', label: 'WordPress sites',
        descriptionKey: 'app.setupStepIntent.blogsStoresContentSitesWithManaged', description: 'Blogs, stores, content sites with managed MySQL and PHP',
        icon: Globe,
    },
    {
        id: 'web-apps',
        labelKey: 'app.setupStepIntent.webApplications', label: 'Web services',
        descriptionKey: 'app.setupStepIntent.nodeJsPythonPhpOrDocker', description: 'Node.js, Python, PHP, or Docker-based services',
        icon: Code,
    },
    {
        id: 'self-hosted',
        labelKey: 'app.setupStepIntent.selfHostedServices', label: 'Self-hosted services',
        descriptionKey: 'app.setupStepIntent.nextcloudVaultwardenWikiJsMediaServers', description: 'Nextcloud, Vaultwarden, Wiki.js, media servers',
        icon: Server,
    },
    {
        id: 'devops',
        labelKey: 'app.setupStepIntent.devopsMonitoring', label: 'DevOps and monitoring',
        descriptionKey: 'app.setupStepIntent.ciCdGrafanaPrometheusLogAggregation', description: 'CI/CD, Grafana, Prometheus, log aggregation',
        icon: GitBranch,
    },
];
