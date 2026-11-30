=============================
HOPE Sync
=============================


[![Test](https://github.com/unicef/hope-sync/actions/workflows/test.yml/badge.svg)](https://github.com/unicef/hope-sync/actions/workflows/test.yml)
[![Lint](https://github.com/unicef/hope-sync/actions/workflows/lint.yml/badge.svg)](https://github.com/unicef/hope-sync/actions/workflows/lint.yml)
[![codecov](https://codecov.io/github/unicef/hope-sync/graph/badge.svg?token=FBUB7HML5S)](https://codecov.io/github/unicef/hope-sync)
[![Documentation](https://github.com/unicef/hope-sync/actions/workflows/docs.yml/badge.svg)](https://unicef.github.io/hope-sync/)
[![Pypi](https://badge.fury.io/py/unicef-hope-sync.svg)](https://badge.fury.io/py/unicef-hope-sync)
[![Docker Pulls](https://img.shields.io/docker/pulls/unicef/hope-sync)](https://hub.docker.com/repository/docker/unicef/hope-sync/tags)

Simple django app to expose system infos like libraries version, database server.

Easy to extend to add custom checks.

## Features


    - dump system informations
    - admin integration
    - API to add custom checks
    - simple echo
    - retrieve library version


## Quickstart

Install hope_sync::

    pip install hope_sync

put it in your `INSTALLED_APPS`::

    INSTALLED_APPS=[
        ...
        'hope_sync'
    ]

add relevant entries in your url.conf::

    urlpatterns = (
        ....
        url(r'', include(hope_sync.urls)),
    )
