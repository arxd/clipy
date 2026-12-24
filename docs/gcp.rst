====
GCP
====

Several files work together to deploy code to google cloud engine instances.

* tools.gcloud: All GCP manipulation uses the gcloud command line tool instead of terraform or interacting with the web console.  ``default_project_id`` and ``default_zone`` need to be set in the config file so that gcloud commands target the correct project.
* lib.setup_system: The instance-setup journal and helpful setup commands.
* cli.lifecycle: Used on the instance to setup the environment and run the app
* cli.gcp: Helpful gcloud commands and instance setup.


Infrastructure
----------------

The GCP infrastructure starts off with a default network and not much else.
``./cli.py gcp init-infrastructure`` needs to be called one time to setup the projects infrastructure.

Importantly, ``cli_gcp.py::init_infrastructure`` needs to be programmed to create the needed resources.
In general, the resources are prefixed with the project name and optionally the target.


Images
-------

By default, instances are spawned from the most recent image of the `image_family` family.
Initially, when no family image exists, or when the image software needs to be upgraded or changed, a new image needs to be created.

Creating an image requires spawning an instance starting with a generic (debian) base image:

.. code-block:: console

    $ ./cli.py gcp spawn bld -i debian-cloud/debian-13

Next, the blank image is setup:

.. code-block:: console

    $ ./cli.py -t stage gcp setup bld


Setup
-------

Setup starts in `gcp_cli.py::setup` to bootstrap the image and then proceeds to `gcp_lifecycle.py::setup` to finish the setup.

`gcp_cli.py::setup` runs on the developer's PC and connects to the instance through an IAP tunnel and ssh.
Through SSH it installs rsync, uv, and the default `gce_user` user.
It then copies the source code and executes `gcp_lifecycle.py::setup` on the remote instance.

`gcp_lifecycle.py::setup` executes on the remote instances with ``system=cloud`` and the correct target set.
It performs the remaining setup work via a list of commands.
The `SetupSystem` journal keeps track when commands complete so that if setup needs to be re-run after a failure it can skip already-completed commands.
The ouput of `gcp_lifecycle.py::setup` is kept in ``/home/{gce_user}/local/setup.log``, and the journal in ``/home/{gce_user}/local/setup_journal.json``.



Network Endpoint Group
========================

.. code-block:: console

    $ ./cli.py -t stage gcp neg
    $ ./cli.py -t prod gcp neg


You can SSH into an instance:

.. code-block:: console

    $ ./cli.py gcp ssh <instance-name>
    # Or if you already have an IAP connected on port 12345
    $ ./cli.py gcp ssh -p 12345


Deployment
===========

There are two ways to deploy.

1. Inturrupting:  This connects to an instance, stops the server, udpates the code, then starts the server again.
   This will cause a minute of downtime while the code compiles and is installed.  It is not possible to simply rollback (you must re-deploy the previous version).

2. Graceful:  Create a new instance.  Deploy new code to it the same as (1).  Add it to the NEG and remove the old instance.  Shutdown the old instance.
   This will provide an uninturrupted transition to the new code, and a simple way to rollback if needed.


Inturrupting Deploy
--------------------

.. code-block:: console

    $ ./cli.py -t stage gcp setup <instance-name> --deploy


Graceful Deploy
----------------

First start a new instance.

.. code-block:: console

    $ ./cli.py gcp spawn <instance-name>

Do an inturrupting deploy to it.  This takes a minute.

.. code-block:: console

    $ ./cli.py -t stage gcp setup <instance-name> --deploy

Swap it for the current instance.

.. code-block:: console

    $ ./cli.py -t stage gcp neg -a <new-instance> -x <old-instance>

After giving the old instance time to drain all of its users, you can shut it down.

.. code-block:: console
    
    $ ./cli.py gcp inst stop <old-instance>

When you're confident you won't need to rollback to it, you can delete the old instance (and its associated disk).

.. code-block:: console

    $ ./cli.py gcp inst delete <old-instance> --disk


Staging Shutdown
================

The staging instance can be stopped to save money when it is not needed:

.. code-block:: console

    $ ./cli.py -t stage gcp neg
    $ ./cli.py gcp inst stop <stage-instance>

    # And later started when needed
    $ ./cli.py gcp inst start <stage-instance>
