const menuPreview = document.querySelector('.redacted-menu-video video');
const menuTrigger = document.querySelector('.redacted-video-trigger');
const menuPause = document.querySelector('.redacted-video-pause');
const menuViewer = document.querySelector('#menu-video-viewer');

if (menuPreview && menuTrigger && menuPause && menuViewer) {
    const expandedVideo = menuViewer.querySelector('video');
    const closeVideo = menuViewer.querySelector('.image-lightbox-close');
    let resumePreview = true;
    let playbackPosition = 0;

    const playVideo = video => video.play().catch(() => {});
    const updatePauseLabel = () => {
        menuPause.textContent = menuPreview.paused ? 'Play animation' : 'Pause animation';
    };

    menuPreview.addEventListener('play', updatePauseLabel);
    menuPreview.addEventListener('pause', updatePauseLabel);
    menuPreview.muted = true;
    playVideo(menuPreview);

    menuPause.addEventListener('click', () => {
        if (menuPreview.paused) playVideo(menuPreview);
        else menuPreview.pause();
    });

    expandedVideo.addEventListener('loadedmetadata', () => {
        expandedVideo.currentTime = playbackPosition;
    });

    menuTrigger.addEventListener('click', () => {
        resumePreview = !menuPreview.paused;
        playbackPosition = menuPreview.currentTime;
        menuPreview.pause();
        expandedVideo.muted = true;
        menuViewer.showModal();
        if (expandedVideo.readyState >= 1) expandedVideo.currentTime = playbackPosition;
        playVideo(expandedVideo);
        closeVideo.focus();
    });

    closeVideo.addEventListener('click', () => menuViewer.close());
    menuViewer.addEventListener('click', event => {
        if (event.target !== menuViewer) return;
        const bounds = menuViewer.getBoundingClientRect();
        if (event.clientX < bounds.left || event.clientX > bounds.right ||
            event.clientY < bounds.top || event.clientY > bounds.bottom) menuViewer.close();
    });
    menuViewer.addEventListener('close', () => {
        expandedVideo.pause();
        menuPreview.currentTime = expandedVideo.currentTime;
        if (resumePreview) playVideo(menuPreview);
        menuTrigger.focus({ preventScroll: true });
    });
}
