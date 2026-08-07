pipeline {
    agent none

    options {
        skipDefaultCheckout(true)
        disableConcurrentBuilds()
        timestamps()
        timeout(time: 45, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '20', artifactNumToKeepStr: '10'))
    }

    parameters {
        booleanParam(
            name: 'BUILD_CONTAINER',
            defaultValue: true,
            description: 'Build the Docker image on a Docker-capable node.'
        )
    }

    stages {
        stage('Test') {
            agent { label 'linux-python' }
            steps {
                checkout scm
                sh '''
                    set -eu
                    export UV_INSTALL_DIR="$WORKSPACE/.uv/bin"
                    export PATH="$UV_INSTALL_DIR:$PATH"
                    if ! command -v uv >/dev/null 2>&1; then
                        curl -LsSf https://astral.sh/uv/install.sh | sh
                    fi
                    command -v uv
                    uv python install 3.14
                    uv sync --locked --python 3.14
                    uv run ruff check .
                    uv run basedpyright --level error
                    uv run pytest --cov-report=xml --junitxml=pytest-report.xml
                '''
            }
            post {
                always {
                    junit testResults: 'pytest-report.xml', allowEmptyResults: true
                    archiveArtifacts artifacts: 'coverage.xml', allowEmptyArchive: true
                    cleanWs(deleteDirs: true, notFailBuild: true)
                }
            }
        }

        stage('Build Package') {
            agent { label 'linux-python' }
            steps {
                checkout scm
                sh '''
                    set -eu
                    export UV_INSTALL_DIR="$WORKSPACE/.uv/bin"
                    export PATH="$UV_INSTALL_DIR:$PATH"
                    if ! command -v uv >/dev/null 2>&1; then
                        curl -LsSf https://astral.sh/uv/install.sh | sh
                    fi
                    command -v uv
                    uv python install 3.14
                    uv sync --locked --python 3.14
                    rm -rf dist
                    uv build
                '''
                archiveArtifacts artifacts: 'dist/*', fingerprint: true
            }
            post {
                always {
                    cleanWs(deleteDirs: true, notFailBuild: true)
                }
            }
        }

        stage('Build Container') {
            when {
                expression { params.BUILD_CONTAINER }
            }
            agent { label 'linux-docker' }
            steps {
                checkout scm
                sh '''
                    set -eu
                    docker build --pull -t discfoundry:${BUILD_TAG} .
                    docker run --rm discfoundry:${BUILD_TAG} python3.14 -c \
                        'import discfoundry; print("DiscFoundry container import OK")'
                '''
            }
            post {
                always {
                    cleanWs(deleteDirs: true, notFailBuild: true)
                }
            }
        }
    }
}
