# The Enterprise source on the server must be from the same date or newer than the database; keep this
# Community date close to it, and change both together.
FROM odoo:20.0-20261123
USER root
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --break-system-packages -r /tmp/requirements.txt
USER odoo
