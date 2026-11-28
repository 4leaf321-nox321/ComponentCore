/** 시험의 기구 사양표 — 서버 `spec()["mechanism"]` 의 모양을 줄인 것(기구 도우미 · 창 시험이 함께 쓴다). */
export const MECHANISM_SPEC = {
  label: '기구',
  intro: '파트를 조인트로 잇습니다.',
  only_for: ['multibody'],
  ground: 'ground',
  shared: {
    joints: {
      label: '조인트',
      fields: {
        name: { title: '조인트 이름' },
        type: { enum: ['fixed', 'revolute', 'translational'], labels: { fixed: '고정', revolute: '회전', translational: '미끄럼' }, default: 'revolute' },
        base: { title: '기준 파트', default: 'ground' },
        action: { title: '움직이는 파트' },
        cs: { title: '좌표계' },
      },
      required: ['name', 'action', 'cs'],
    },
    force_elements: {
      label: '힘 요소',
      fields: {
        name: { title: '이름' },
        type: { enum: ['spring_damper', 'bushing'], labels: { spring_damper: '스프링-댐퍼', bushing: '부싱' } },
        base: { title: '기준 파트' },
        action: { title: '움직이는 파트' },
        base_at: { title: '기준 쪽 좌표계', only_for: ['spring_damper'], default: '' },
        action_at: { title: '움직이는 쪽 좌표계', only_for: ['spring_damper'], default: '' },
        cs: { title: '좌표계', only_for: ['bushing'], default: '' },
        stiffness: { title: '강성' },
        rotational_stiffness: { title: '회전 강성', only_for: ['bushing'] },
      },
      required: ['name', 'action'],
    },
  },
  case: {
    drivers: {
      label: '구동',
      fields: {
        name: { title: '구동 이름' },
        joint: { title: '조인트' },
        kind: {
          title: '구동 종류',
          enum: ['angle', 'angular_velocity', 'displacement', 'velocity'],
          labels: { angle: '회전각', angular_velocity: '각속도', displacement: '변위', velocity: '속도' },
          default: 'angular_velocity',
        },
        value: { title: '크기' },
        unit: { title: '단위' },
        curve: { title: '시간 곡선' },
        time_table: { title: '시간별 배율', hidden: true },
      },
      required: ['name', 'joint'],
    },
    body_loads: {
      label: '바디 외력',
      fields: { name: { title: '이름' }, type: { enum: ['force', 'torque'] }, body: { title: '파트' }, cs: { title: '좌표계' }, magnitude: { title: '크기' }, direction: { title: '방향' } },
      required: ['name', 'body', 'cs', 'magnitude'],
    },
    histories: {
      label: '시간 이력',
      fields: {
        type: { enum: ['joint_reaction', 'body_motion'] },
        joint: { title: '조인트', only_for: ['joint_reaction'] },
        body: { title: '파트', only_for: ['body_motion'] },
        at: { title: '좌표계', only_for: ['body_motion'] },
      },
      required: ['type'],
    },
  },
  drivers_of: { fixed: [], revolute: ['angle', 'angular_velocity'], translational: ['displacement', 'velocity'] },
  rotation_units: { angle: ['deg', 'rad'], angular_velocity: ['rad/s', 'deg/s', 'rpm'] },
}
