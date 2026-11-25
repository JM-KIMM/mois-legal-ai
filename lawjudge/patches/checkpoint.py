def _save(self, run_id, stages, results):
    """Freeze completed articles so cancellation cannot discard or extend them."""
    import copy
    from local_app.cancellation import current, check
    control = current.get()
    if control is None:
        return OriginalPipeline._save(self, run_id, stages, results)
    if results:
        frozen_stages, frozen_results = copy.deepcopy((stages, results))
        completed = len(frozen_results)
        total = len(frozen_stages['input'])
        def persist():
            frozen_stages['completion'] = [{
                'status': 'interrupted' if control.event.is_set() else ('complete' if completed == total else 'in_progress'),
                'completed_articles': completed, 'total_articles': total,
            }]
            OriginalPipeline._save(self, run_id, frozen_stages, frozen_results)
        control.pending_save = persist
        control.partial_run = (run_id, frozen_stages, frozen_results)
        # Persist each finished article, not only a closure in process memory.
        # This also preserves progress if the window/app closes before cancel
        # has had a chance to finish.
        persist()
    check()
