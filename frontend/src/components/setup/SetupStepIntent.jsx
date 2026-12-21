import { useState } from 'react';
import { Check } from 'lucide-react';
import { USE_CASE_OPTIONS } from './useCaseOptions';

import { useTranslation } from 'react-i18next';
import { translateLabel } from '../../i18n/labels';
import { Button as SharedButton } from '@/components/ui/button';

const SetupStepIntent = ({ selections, onComplete }) => {
    const { t } = useTranslation();
    const [selectedSet, setSelectedSet] = useState(new Set(selections || []));

    function toggleSelection(id) {
        setSelectedSet((prev) => {
            const next = new Set(prev);
            if (next.has(id)) {
                next.delete(id);
            } else {
                next.add(id);
            }
            return next;
        });
    }

    function handleContinue() {
        onComplete(Array.from(selectedSet));
    }

    return (
        <div className="wizard-step">
            <h2 className="wizard-step-title">{t('app.setupStepIntent.whatWillYouUseThisServer', 'What will you use this server for?')}</h2>
            <p className="wizard-step-description">
                {t('app.setupStepIntent.selectAllThatApplyThisHelps', 'Select all that apply. This helps us tailor recommendations for you.')}
            </p>

            <div className="option-grid">
                {USE_CASE_OPTIONS.map((option) => {
                    const Icon = option.icon;
                    const isSelected = selectedSet.has(option.id);
                    return (
                        <SharedButton variant="unstyled"
                            key={option.id}
                            type="button"
                            aria-pressed={isSelected}
                            className={`option-card${isSelected ? ' selected' : ''}`}
                            onClick={() => toggleSelection(option.id)}
                        >
                            <span className="option-card-check">
                                <Check size={14} />
                            </span>
                            <span className="option-card-icon">
                                <Icon size={20} />
                            </span>
                            <span className="option-card-label">{translateLabel(t, option)}</span>
                            <span className="option-card-desc">{translateLabel(t, option, 'description')}</span>
                        </SharedButton>
                    );
                })}
            </div>

            <div className="wizard-nav wizard-nav--flush">
                <SharedButton variant="unstyled" type="button" className="btn-wizard-next" onClick={handleContinue}>
                    {t('common.actions.continue', 'Continue')}
                </SharedButton>
            </div>
        </div>
    );
};

export default SetupStepIntent;
