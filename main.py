def main():
    # instrumentations
    from instrumentations.import_timer import ImportTimer
    import_timer = ImportTimer.instrument()

    # misc
    from sxpat.utils.timer import default_counter
    start_time = default_counter()

    # > parse arguments and prepare specifications
    from sxpat.specifications import Specifications
    specs_obj = Specifications.parse_args()

    # > create wanted directories
    from sxpat.utils.filesystem import FS
    for _dir in specs_obj.path.run.folders: FS.mkdir(_dir)

    # > prepare logging, once the run folder (and the log inside it) exists
    from sxpat.utils.log import log
    log.configure(specs_obj.path.run.run_log, debug=specs_obj.debug)
    log.result(f'id: {specs_obj.run_id}')
    log.result(f'directory: {specs_obj.path.run.base_folder}')

    # > prepare storage
    from sxpat.utils.storage import LiveStorage, AppendStorage
    specs_obj.stats_storage = LiveStorage(specs_obj.path.run.run_stats)
    specs_obj.details_storage = AppendStorage(specs_obj.path.run.run_details)

    # > run system
    from sxpat.xplore import explore_grid, print_results
    #
    try:
        specs_obj.details_storage.add(specs_obj.constant_fields)

        # run the exploration
        results = explore_grid(specs_obj)
        # print results for each relevance of metrics
        log.set_context()
        print_results(results)

        # if no exception
        specs_obj.details_storage.add(exception='')

    except BaseException as ex:
        # if exception
        specs_obj.details_storage.add(exception=repr(ex))
        # leave the live line on screen, marked, so that the traceback starts below it
        log.close(marker='interrupted' if isinstance(ex, KeyboardInterrupt) else 'failed')
        raise ex

    finally:
        # timings
        specs_obj.details_storage.add(total_time=default_counter() - start_time)
        specs_obj.details_storage.add(import_time=import_timer.time)

        # gracefully close storages
        specs_obj.stats_storage.close()
        specs_obj.details_storage.close()

        # stop rendering the progress line (idempotent)
        log.close()

    # > remove temporary files
    if not specs_obj.debug: FS.rmdir(specs_obj.path.run.temporary, True)

    # > archive run (and delete raw files)
    if specs_obj.should_archive:
        from sxpat.utils.archive import archive_txz
        # create archive
        archive_path = f'{specs_obj.path.run.base_folder.rstrip('/\\')}.txz'
        archive_txz(archive_path, specs_obj.path.run.base_folder)
        # delete raw files
        if not specs_obj.debug: FS.rmdir(specs_obj.path.run.base_folder, recursive=True)


if __name__ == '__main__': main()
