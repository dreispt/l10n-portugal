-- Configure fiscal providers to use test credentials after neutralization.
UPDATE l10n_pt_fiscal_provider
   SET mode = 'test';
