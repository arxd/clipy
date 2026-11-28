===========
Security
===========

The overall goal is to keep things simple because sipler systems are easier to understand and allow fewer unexpected vuneralbilites.

The project has a hierarchy of roles starting with the owner (root) role.
Developer's GPG keys are assigned to the roles by a developer.

.. code-block:: console

    $ ./cli.py vault create
    $ ./cli.py vault roles -h


Secrets
=========

Each role can see a dictionary of relevant json secrets.
After decryption, the goal is to get the secret to its destination as directly as possible without hitting any longterm storage, and then removing all traces of itself.
So the plaintext should never be stored on disk or be logged, etc.


ConfigVar
===========

The ultimate consumer of the secret should use a ConfigVar.

In testing and local development target environments secrets are not needed so a simple default value can be used.
In staging/production environments a `Secret(...)` can be set in config.py and the secret will be safetly handled.


GCE
====

The instance will run multiple different server processes that run as different linux users.
Those linux users will have their own GPG key on disk for to their application role.

Those GPG keys are then exposed to anyone with root access to the machine.

Since _`OS Login <https://cloud.google.com/compute/docs/oslogin?utm_source=chatgpt.com>` is used for ssh access, IAM permissions dictate permissions.
* roles/compute.osLogin is for a normal, unprivledged user login.  They won't be able to see any of the GPG keys.
* roles/compute.osAdminLogin is for a root login.  They can see all the keys.

It's not possible to login directly as root, but only as an osAdminLogin followed by a `sudo -i`.

For extra security, osAdminLogin should only be temporarily given when needed.


Service Accounts
-----------------

Google gives the ability to attach a service account to an instance.
We are not using that because any linux user gets to use that service account and we want more granular control.
Instead, any service account needed by your application role will be in your secrets.


Google Cloud Secret Manager
----------------------------

This is not used because it's not needed.  Also, the secrets can be read by Google.
