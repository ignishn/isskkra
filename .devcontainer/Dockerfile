FROM mcr.microsoft.com/devcontainers/python:2-3.13-trixie AS base

ENV DEBIAN_FRONTEND=noninteractive
ENV UV_LINK_MODE=copy
RUN pip install uv
RUN rm -f /etc/apt/sources.list.d/yarn.list && apt update && apt install -y ffmpeg curl xz-utils
RUN curl -L https://nixos.org/nix/install | sh -s -- --daemon


FROM base AS devcontainer

ARG USERNAME=USERNAME
ARG USER_UID=1000
ARG USER_GID=$USER_UID

RUN /nix/var/nix/profiles/default/bin/nix-env --install --attr \
        nixpkgs.nil \
        nixpkgs.nixd \
        nixpkgs.alejandra \
        nixpkgs.nixfmt \
        nixpkgs.gnused
RUN chsh vscode -s /bin/bash
RUN if id -u $USER_UID ; then userdel `id -un $USER_UID` ; fi
RUN groupadd --gid $USER_GID $USERNAME \
    && useradd --uid $USER_UID --gid $USER_GID -m $USERNAME \
    && echo $USERNAME ALL=\(root\) NOPASSWD:ALL > /etc/sudoers.d/$USERNAME \
    && chmod 0440 /etc/sudoers.d/$USERNAME

ENV HOME /home/${USERNAME}
ENV PYTHONPATH "${PYTHONPATH}:generated"

USER ${USERNAME}

CMD [ "/bin/bash" ]
