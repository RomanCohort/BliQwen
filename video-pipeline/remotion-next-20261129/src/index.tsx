import React from 'react';
import {Composition, registerRoot} from 'remotion';
import {Daily, type DailyProps} from './video';
import {buildTimeline} from './upstream/timeline/timeline';

const empty: DailyProps = {
  job: {title: '', paper: '', date: '', sceneRows: [], figures: []},
  voice: {version: 2, meta: {}, scenes: []},
};

const Root: React.FC = () => <Composition id="DailyZH" component={Daily}
  width={1280} height={720} fps={30} durationInFrames={1} defaultProps={empty}
  calculateMetadata={({props}) => ({durationInFrames: buildTimeline(props.voice).durationInFrames})}/>;

registerRoot(Root);
